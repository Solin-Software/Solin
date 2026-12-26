const byId = (id) => document.getElementById(id);
const messages = JSON.parse(document.body.dataset.messages);
const percent = new Intl.NumberFormat(document.documentElement.lang, { style: "percent" });
const text = (key, values = {}) =>
  messages[key].replace(/\{(\w+)\}/g, (match, name) => String(values[name] ?? match));

const KINDS = { pdf: "document", jwpub: "book", jwlplaylist: "list", solinplaylist: "list" };
const kind = ({ name, type }) =>
  KINDS[name.split(".").pop().toLowerCase()] ?? /^(image|video|audio)(?=\/)/.exec(type)?.[0] ?? "document";

function size(bytes) {
  const step = Math.min(3, Math.max(1, Math.floor(Math.log(bytes || 1) / Math.log(1000))));
  const format = { style: "unit", unit: ["kilobyte", "megabyte", "gigabyte"][step - 1], maximumFractionDigits: 1 };
  return new Intl.NumberFormat(document.documentElement.lang, format).format(bytes / 1000 ** step);
}

const icon = (element, name) => element.querySelector("use").setAttribute("href", `#${name}`);

// One file at a time keeps the order chosen by the sender and does not split the Wi-Fi bandwidth.
const items = [];
let current = null;
let ended = false;

const wait = (milliseconds) => new Promise((resolve) => setTimeout(resolve, milliseconds));
const pending = () => items.filter((item) => item.state === "waiting" || item.state === "sending");

class Failure extends Error {
  constructor(reason) {
    super(reason);
    this.reason = reason;
  }
}

function show(item, state, message, progress = item.bar.value) {
  item.state = state;
  item.row.className = state;
  item.status.textContent = message;
  item.bar.value = progress;
  item.bar.hidden = state !== "waiting" && state !== "sending";
  const retry = item.retryable && (state === "failed" || state === "cancelled");
  item.action.hidden = !retry && item.bar.hidden;
  icon(item.action, retry ? "retry" : "close");
  icon(item.row.querySelector(".result"), state === "sent" ? "check" : "alert");
  item.action.setAttribute("aria-label", text(retry ? "retry" : "cancel", { name: item.file.name }));
}

function summarize() {
  const sent = items.filter((item) => item.state === "sent").length;
  const summary = text("summary", { sent, total: items.length });
  // Repeating the same status would make screen readers announce it again.
  if (byId("summary").textContent !== summary) byId("summary").textContent = summary;
  byId("transfers").hidden = !items.length;
  byId("keep").hidden = !pending().length;
}

function finish() {
  ended = true;
  byId("ended").textContent = messages.ended;
  byId("ended").hidden = false;
  for (const picker of document.querySelectorAll(".picker")) picker.hidden = true;
  for (const item of items) {
    item.retryable = false;
    if (item.state !== "sent") show(item, "failed", messages.ended);
  }
  summarize();
}

async function reserve(item) {
  for (;;) {
    const response = await fetch("uploads", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name: item.file.name, size: item.file.size }),
      signal: item.abort.signal,
    });
    if (response.status === 404) throw new Failure("ended");
    const reply = await response.json();
    if (response.ok) return reply.id;
    if (reply.error !== "busy") throw new Failure(reply.error);
    await wait(1500);
    if (item.abort.signal.aborted) throw new Failure("cancelled");
  }
}

function transfer(item, id) {
  // Fetch does not report how much of a body was sent.
  return new Promise((resolve, reject) => {
    const request = new XMLHttpRequest();
    item.abort.signal.addEventListener("abort", () => request.abort(), { once: true });
    request.upload.addEventListener("progress", ({ loaded }) => {
      const done = Math.min(1, loaded / item.file.size);
      show(item, "sending", done < 1 ? text("sending", { percent: percent.format(done) }) : messages.finishing, done);
    });
    request.addEventListener("load", () => {
      if (request.status === 201) resolve();
      else reject(new Failure(request.status === 500 ? "storage" : "network"));
    });
    request.addEventListener("error", () => reject(new Failure("network")));
    request.addEventListener("abort", () => reject(new Failure("cancelled")));
    request.open("PUT", `uploads/${id}`);
    request.send(item.file);
  });
}

async function reachable() {
  try {
    return (await fetch("status", { cache: "no-store" })).ok;
  } catch {
    return false;
  }
}

async function send(item) {
  item.abort = new AbortController();
  show(item, "sending", text("sending", { percent: percent.format(0) }), 0);
  try {
    await transfer(item, await reserve(item));
    show(item, "sent", messages.sent, 1);
  } catch (error) {
    const reason = item.abort.signal.aborted ? "cancelled" : (error.reason ?? "network");
    if (reason === "ended") return finish();
    item.retryable = ["cancelled", "network", "space", "storage"].includes(reason);
    show(item, reason === "cancelled" ? reason : "failed", messages[reason]);
    // Without a connection the rest of the queue would only fail one by one.
    if (reason === "network" && !(await reachable())) {
      item.offline = true;
      for (const other of items.filter((candidate) => candidate.state === "waiting")) {
        other.offline = true;
        show(other, "failed", messages.network);
      }
    }
  }
}

async function pump() {
  if (current || ended) return;
  while (!ended && (current = items.find((item) => item.state === "waiting"))) {
    await send(current);
    summarize();
  }
  current = null;
}

function add(files) {
  for (const file of files) {
    const row = byId("row").content.firstElementChild.cloneNode(true);
    const item = {
      file,
      row,
      bar: row.querySelector("progress"),
      status: row.querySelector(".status"),
      action: row.querySelector(".action"),
      retryable: true,
    };
    icon(row, kind(file));
    row.querySelector(".name").textContent = row.title = file.name;
    row.querySelector(".size").textContent = size(file.size);
    item.bar.setAttribute("aria-label", file.name);
    item.action.addEventListener("click", () => {
      if (item.state === "sending") item.abort.abort();
      else if (item.state === "waiting") show(item, "cancelled", messages.cancelled);
      else for (const other of item.offline ? items.filter((candidate) => candidate.offline) : [item]) {
        other.offline = false;
        show(other, "waiting", messages.waiting, 0);
      }
      summarize();
      pump();
    });
    show(item, "waiting", messages.waiting, 0);
    items.push(item);
    byId("files").append(row);
  }
  summarize();
  pump();
}

const input = byId("input");
const zone = byId("zone");
input.addEventListener("change", () => {
  add(input.files);
  // Choosing the same file again must raise another change event.
  input.value = "";
});
for (const name of ["dragenter", "dragover"])
  zone.addEventListener(name, (event) => {
    event.preventDefault();
    zone.classList.add("over");
  });
for (const name of ["dragleave", "drop"]) zone.addEventListener(name, () => zone.classList.remove("over"));
zone.addEventListener("drop", (event) => {
  event.preventDefault();
  add(event.dataTransfer.files);
});
addEventListener("beforeunload", (event) => {
  if (!ended && pending().length) event.preventDefault();
});
