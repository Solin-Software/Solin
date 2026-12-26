const HEADER_OFFSET = 4;
const VISIBLE_THRESHOLD = Number.EPSILON;
const SMALL_CARD_WIDTH = 120;
const decoder = new TextDecoder("utf-8", { fatal: true });

function clearPreview(canvas) {
  if (!canvas?.hasAttribute("data-live")) return;
  canvas.removeAttribute("data-live");
  canvas.width = 1;
  canvas.height = 1;
}

function previewLimit(value) {
  const limit = Number(value);
  return Number.isSafeInteger(limit) && limit > 0 ? limit : 0;
}

function readBatch(data, batchSize) {
  if (!(data instanceof ArrayBuffer) || data.byteLength < HEADER_OFFSET) return null;
  const headerLength = new DataView(data).getUint32(0);
  let offset = HEADER_OFFSET + headerLength;
  if (!headerLength || offset > data.byteLength) return null;

  let header;
  try {
    header = JSON.parse(decoder.decode(new Uint8Array(data, HEADER_OFFSET, headerLength)));
  } catch {
    return null;
  }
  if (typeof header?.contextId !== "string" || !Number.isSafeInteger(header.subscriptionId) ||
      header.subscriptionId < 1 || !Number.isSafeInteger(header.sequence) || header.sequence < 1 ||
      (header.mimeType !== undefined && header.mimeType !== "image/webp") ||
      !Array.isArray(header.frames) ||
      header.frames.length > batchSize) return null;

  const frames = new Map();
  for (const frame of header.frames) {
    if (typeof frame?.sceneId !== "string" || !Number.isSafeInteger(frame.length) ||
        frame.length < 0 || offset + frame.length > data.byteLength || frames.has(frame.sceneId)) {
      return null;
    }
    frames.set(frame.sceneId, new Uint8Array(data, offset, frame.length));
    offset += frame.length;
  }
  return offset === data.byteLength ? { ...header, frames } : null;
}

export class ScenePreviews {
  #root;
  #url;
  #batchSize;
  #sceneLimit;
  #contextId = null;
  #pageActive = true;
  #targets = new Map();
  #visible = new Set();
  #observer = null;
  #resize = null;
  #socket = null;
  #subscription = null;
  #nextSubscriptionId = 0;
  #retry = 0;
  #retryTimer = 0;

  constructor(root, url) {
    this.#root = root;
    this.#url = url;
    this.#batchSize = previewLimit(root.dataset.previewBatchSize);
    this.#sceneLimit = previewLimit(root.dataset.previewSceneLimit);
    document.addEventListener("visibilitychange", () => this.#updateObservation());
    window.addEventListener("pagehide", () => {
      this.#pageActive = false;
      this.#updateObservation();
    });
    window.addEventListener("pageshow", () => {
      this.#pageActive = true;
      this.#updateObservation();
    });
  }

  setContext(contextId) {
    if (contextId === this.#contextId) return;
    this.#stopObserving();
    this.#contextId = contextId;
    this.#updateObservation();
  }

  setTargets(targets) {
    for (const [id, canvas] of this.#targets) {
      if (targets.get(id) === canvas) continue;
      this.#observer?.unobserve(canvas);
      this.#resize?.unobserve(canvas);
      this.#visible.delete(canvas);
    }
    for (const [id, canvas] of targets) {
      if (this.#targets.get(id) !== canvas) this.#observer?.observe(canvas);
    }
    this.#targets = targets;
    this.#syncSubscription();
  }

  #canWatch() {
    return this.#batchSize > 0 && this.#sceneLimit > 0 && this.#contextId !== null &&
      this.#pageActive && !document.hidden;
  }

  #updateObservation() {
    if (!this.#canWatch()) {
      this.#stopObserving();
      return;
    }
    if (this.#observer || typeof IntersectionObserver !== "function" ||
        typeof createImageBitmap !== "function") return;

    if (typeof ResizeObserver === "function") {
      this.#resize = new ResizeObserver(() => this.#syncSubscription());
    }
    const observer = new IntersectionObserver((entries) => {
      if (this.#observer !== observer) return;
      for (const { target, isIntersecting, intersectionRatio } of entries) {
        if (target.isConnected && isIntersecting && intersectionRatio >= VISIBLE_THRESHOLD) {
          this.#visible.add(target);
          this.#resize?.observe(target);
        } else {
          this.#visible.delete(target);
          this.#resize?.unobserve(target);
        }
      }
      this.#syncSubscription();
    }, { root: this.#root, threshold: VISIBLE_THRESHOLD });
    this.#observer = observer;
    for (const canvas of this.#targets.values()) observer.observe(canvas);
  }

  #stopObserving() {
    this.#observer?.disconnect();
    this.#observer = null;
    this.#resize?.disconnect();
    this.#resize = null;
    this.#visible.clear();
    this.#close();
  }

  #visibleScenes() {
    const sceneIds = [];
    for (const [id, canvas] of this.#targets) {
      if (this.#visible.has(canvas)) sceneIds.push(id);
      if (sceneIds.length === this.#sceneLimit) break;
    }
    return sceneIds;
  }

  #syncSubscription() {
    const sceneIds = this.#visibleScenes();
    if (!this.#canWatch() || !sceneIds.length) {
      this.#close();
      return;
    }
    if (!this.#socket) {
      if (!this.#retryTimer) this.#open();
      return;
    }
    if (this.#socket.readyState !== WebSocket.OPEN) return;

    // All previews use the same grid track or mobile thumbnail width, independent of bitmap resolution.
    const cardWidth = Math.ceil(this.#targets.get(sceneIds[0]).getBoundingClientRect().width);
    if (cardWidth <= 0) return;
    const selected = this.#subscription?.sceneIds;
    if (selected?.size === sceneIds.length && sceneIds.every((id) => selected.has(id)) &&
        (cardWidth <= SMALL_CARD_WIDTH) === (this.#subscription.cardWidth <= SMALL_CARD_WIDTH)) return;
    const subscription = {
      contextId: this.#contextId,
      subscriptionId: ++this.#nextSubscriptionId,
      cardWidth,
      sceneIds: new Set(sceneIds),
    };
    for (const id of selected ?? []) {
      if (!subscription.sceneIds.has(id)) clearPreview(this.#targets.get(id));
    }
    this.#subscription = subscription;
    this.#socket.send(JSON.stringify({ type: "subscribe", ...subscription, sceneIds }));
  }

  #open() {
    const socket = new WebSocket(this.#url);
    this.#socket = socket;
    socket.binaryType = "arraybuffer";
    socket.addEventListener("open", () => {
      if (socket === this.#socket) this.#syncSubscription();
    });
    socket.addEventListener("message", (event) => void this.#receive(socket, event.data));
    socket.addEventListener("error", () => socket.close());
    socket.addEventListener("close", (event) => {
      if (socket !== this.#socket) return;
      this.#socket = null;
      this.#clearSubscription();
      if (!this.#canWatch() || !this.#visibleScenes().length || [4401, 4403].includes(event.code)) return;
      const delay = Math.min(15_000, 500 * 2 ** this.#retry++) * (0.8 + Math.random() * 0.4);
      this.#retryTimer = window.setTimeout(() => {
        this.#retryTimer = 0;
        this.#syncSubscription();
      }, delay);
    });
  }

  #close() {
    window.clearTimeout(this.#retryTimer);
    this.#retryTimer = 0;
    this.#retry = 0;
    const socket = this.#socket;
    this.#socket = null;
    this.#clearSubscription();
    if (socket && socket.readyState < WebSocket.CLOSING) socket.close();
  }

  #clearSubscription() {
    for (const id of this.#subscription?.sceneIds ?? []) clearPreview(this.#targets.get(id));
    this.#subscription = null;
  }

  async #receive(socket, data) {
    if (socket !== this.#socket || !this.#canWatch()) return;
    const batch = readBatch(data, this.#batchSize);
    if (!batch) {
      socket.close(4002, "Invalid preview batch");
      return;
    }

    const subscription = this.#subscription;
    if (subscription?.subscriptionId === batch.subscriptionId && subscription.contextId === batch.contextId) {
      const updates = [];
      for (const [id, bytes] of batch.frames) {
        if (subscription.sceneIds.has(id)) {
          updates.push(this.#replacePreview(socket, subscription, id, bytes, batch.mimeType));
        }
      }
      await Promise.all(updates);
    }
    if (socket === this.#socket && socket.readyState === WebSocket.OPEN && this.#canWatch()) {
      // A batch from the previous subscription can already be in flight on this socket.
      socket.send(JSON.stringify({ type: "ack", sequence: batch.sequence }));
      this.#retry = 0;
    }
  }

  #canDraw(socket, subscription, id, canvas) {
    return socket === this.#socket && subscription === this.#subscription && this.#canWatch() &&
      this.#targets.get(id) === canvas && this.#visible.has(canvas);
  }

  async #replacePreview(socket, subscription, id, bytes, mimeType = "image/jpeg") {
    const canvas = this.#targets.get(id);
    if (!this.#canDraw(socket, subscription, id, canvas)) return;
    if (bytes.byteLength === 0) {
      clearPreview(canvas);
      return;
    }
    let bitmap;
    try {
      bitmap = await createImageBitmap(new Blob([bytes], { type: mimeType }));
      if (!this.#canDraw(socket, subscription, id, canvas)) return;
      if (canvas.width !== bitmap.width) canvas.width = bitmap.width;
      if (canvas.height !== bitmap.height) canvas.height = bitmap.height;
      canvas.getContext("2d").drawImage(bitmap, 0, 0);
      canvas.setAttribute("data-live", "");
    } catch {
      if (this.#canDraw(socket, subscription, id, canvas)) clearPreview(canvas);
    } finally {
      bitmap?.close();
    }
  }
}
