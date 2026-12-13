import { byId, element, uiIcon } from "../../shared/scripts/dom.js";
import { t } from "../../shared/scripts/i18n.js";
import { formatDuration } from "./format.js";
import { ScenePreviews } from "./scene-previews.js";

const OUTPUTS = [
  { wire: "virtual_camera", field: "virtualCamera", label: "scenes.virtualCamera", icon: "media-video" },
  { wire: "projection", field: "projection", label: "scenes.projection", icon: "projection-output" },
];

const RECORDING_STATUS = {
  starting: "scenes.recordingStarting",
  recording: "scenes.recordingActive",
  stopping: "scenes.recordingStopping",
  failed: "scenes.recordingFailed",
};

const ENGINE_STATUS = {
  preparing: "scenes.preparing",
  unavailable: "scenes.engineUnavailable",
  failed: "scenes.engineFailed",
};

const CAMERA_STATUS = {
  starting: "scenes.cameraStarting",
  recovering: "scenes.cameraRecovering",
  failed: "scenes.cameraFailed",
};

function needsStopConfirmation(recording) {
  return recording.status === "recording";
}

export function canSendSceneCommand(state, command) {
  const { scenes } = state;
  if (!scenes || state.activeTab !== "scenes" || state.connection !== "online" ||
      state.pendingSceneCommand) return false;

  const { recording, outputs } = scenes;
  switch (command.type) {
    case "select_scene": {
      const output = OUTPUTS.find(({ wire }) => wire === command.output);
      return output && outputs[output.field].canSelect &&
        scenes.scenes.some(({ id }) => id === command.sceneId);
    }
    case "set_virtual_camera":
      return outputs.virtualCamera.canToggle && outputs.virtualCamera.enabled !== command.enabled &&
        (command.enabled || !needsStopConfirmation(recording) || command.confirmStop === true);
    case "start_recording":
      return recording.supported && recording.canStart;
    case "stop_recording":
      return recording.canStop;
    default:
      return false;
  }
}

function setText(node, text) {
  if (node.textContent !== text) node.textContent = text;
}

export class ScenesPanel {
  #panel = byId("scenes-panel");
  #grid = byId("scenes-grid");
  #outputs = byId("scenes-outputs");
  #outputsTrigger = this.#outputs.querySelector("summary");
  #cameraToggle = byId("scenes-camera-toggle");
  #recordingToggle = byId("scenes-recording-toggle");
  #dialog = byId("scenes-camera-confirm");
  #previews;
  #send;
  #state;
  #cards = new Map();
  #names = new Map();
  #confirmation = null;
  #clockTimer = 0;

  constructor({ sendCommand, previewUrl }) {
    this.#previews = new ScenePreviews(this.#panel, previewUrl);
    this.#send = sendCommand;

    const mode = byId("scenes-output-mode");
    mode.addEventListener("change", (event) => {
      this.#panel.toggleAttribute("data-dual-output", event.target.value === "both");
      this.#closeOutputs(true);
    });
    document.addEventListener("pointerdown", (event) => {
      if (!this.#outputs.contains(event.target)) this.#closeOutputs();
    });
    this.#outputs.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && this.#outputs.open) {
        event.preventDefault();
        this.#closeOutputs(true);
      }
    });
    this.#cameraToggle.addEventListener("click", () => this.#toggleCamera());
    this.#recordingToggle.addEventListener("click", () => this.#send({
      type: this.#state.scenes.recording.canStop ? "stop_recording" : "start_recording",
    }));
    byId("scenes-confirm-stop").addEventListener("click", () => {
      if (!this.#confirmationIsCurrent()) return;
      this.#dialog.close();
      this.#send({ type: "set_virtual_camera", enabled: false, confirmStop: true });
    });
    this.#dialog.addEventListener("close", () => {
      if (!this.#dialog.open) this.#confirmation = null;
    });
    document.addEventListener("visibilitychange", () => this.#updateClock());
  }

  render(state, previous) {
    this.#state = state;
    const visible = state.view === "app" && state.activeTab === "scenes" && Boolean(state.scenes);
    const scopeChanged = state.serverInstanceId !== previous?.serverInstanceId ||
      state.scenes?.contextId !== previous?.scenes?.contextId;
    if (!visible || scopeChanged) this.#previews.setContext(null);

    const restoreTabFocus = this.#dialog.open && state.view === "app" && !state.scenes;
    if (this.#dialog.open && (!visible || !this.#confirmationIsCurrent())) {
      this.#dialog.close();
    }
    const visibilityChanged = visible !== !this.#panel.hidden;
    this.#panel.hidden = !visible;
    if (restoreTabFocus) byId(`${state.activeTab}-tab`).focus();
    if (scopeChanged) {
      this.#cards.clear();
      this.#names.clear();
      this.#grid.replaceChildren();
      this.#previews.setTargets(new Map());
      this.#panel.scrollTop = 0;
    }
    if (!visible) {
      this.#closeOutputs();
      if (visibilityChanged) this.#updateClock();
      return;
    }

    const { scenes, connection, pendingSceneCommand, profile } = state;
    const snapshotChanged = scenes !== previous?.scenes;
    if (visibilityChanged || snapshotChanged || connection !== previous?.connection ||
        pendingSceneCommand !== previous?.pendingSceneCommand || profile !== previous?.profile) {
      this.#renderCards(scenes.scenes);
      this.#renderOutputs(state);
      this.#panel.toggleAttribute("data-previews", scenes.previewEnabled);
      this.#previews.setContext(connection === "online" && scenes.previewEnabled && scenes.engineStatus === "ready"
        ? scenes.contextId : null);
    }
    if (visibilityChanged || snapshotChanged) this.#updateClock();
  }

  #renderCards(scenes) {
    if (scenes.length === this.#names.size && scenes.every(({ id, name }, index) =>
      this.#names.get(id) === name && this.#grid.children[index] === this.#cards.get(id)?.node)) return;

    this.#names = new Map(scenes.map(({ id, name }) => [id, name]));
    for (const [id, card] of this.#cards) {
      if (this.#names.has(id)) continue;
      card.node.remove();
      this.#cards.delete(id);
    }
    const canvases = new Map();
    for (const [index, scene] of scenes.entries()) {
      const card = this.#cards.get(scene.id) ?? this.#createCard(scene.id);
      setText(card.title, scene.name);
      const current = this.#grid.children[index];
      if (current !== card.node) this.#grid.insertBefore(card.node, current ?? null);
      this.#cards.set(scene.id, card);
      canvases.set(scene.id, card.canvas);
    }
    this.#previews.setTargets(canvases);
  }

  #createCard(id) {
    const node = element("li", { className: "scene-card" });
    const preview = element("div", { className: "scene-preview", attrs: { "aria-hidden": "true" } });
    const canvas = element("canvas", { attrs: { width: 1, height: 1 } });
    preview.append(uiIcon("nav-scenes"), canvas);
    const title = element("h3", { className: "scene-title" });
    const badge = element("span", { className: "scene-camera-badge" });
    const identity = element("div", { className: "scene-identity" });
    const copy = element("div", { className: "scene-copy" });
    copy.append(title, badge);
    identity.append(preview, copy);

    const actions = element("div", { className: "scene-actions" });
    const controls = OUTPUTS.map((output) => {
      const button = element("button", {
        className: "scene-select",
        attrs: { type: "button" },
        dataset: { output: output.wire },
      });
      const label = element("span");
      button.append(uiIcon(output.icon), label);
      button.addEventListener("click", () => this.#send({
        type: "select_scene", output: output.wire, sceneId: id,
      }));
      actions.append(button);
      return { output, button, label };
    });
    node.append(identity, actions);
    return { node, title, badge, canvas, controls };
  }

  #renderOutputs(state) {
    const { scenes, connection, pendingSceneCommand } = state;
    const { outputs, recording } = scenes;
    const locked = connection !== "online" || Boolean(pendingSceneCommand);
    const camera = outputs.virtualCamera;
    this.#cameraToggle.setAttribute("aria-disabled", String(locked || !camera.canToggle));
    setText(this.#cameraToggle, t(camera.enabled ? "scenes.disableCamera" : "scenes.enableCamera"));

    const waitingForMicrophone = recording.status === "starting" && recording.canStop;
    const recordingStatus = waitingForMicrophone
      ? "scenes.recordingAwaitingMicrophone"
      : recording.supported ? RECORDING_STATUS[recording.status] : "scenes.recordingUnavailable";
    const recordingStatusNode = byId("scenes-recording-status");
    const recordingGroup = byId("scenes-recording");
    recordingGroup.dataset.status = recording.status;
    setText(recordingStatusNode, recordingStatus ? t(recordingStatus) : "");
    this.#recordingToggle.hidden = !recording.supported && !recording.canStop;
    this.#recordingToggle.setAttribute("aria-disabled", String(locked || !(recording.canStart || recording.canStop)));
    const active = ["starting", "recording", "stopping"].includes(recording.status);
    this.#recordingToggle.dataset.action = waitingForMicrophone ? "cancel" : active ? "stop" : "record";

    const status = byId("scenes-status");
    const sceneStatus = ENGINE_STATUS[scenes.engineStatus] ??
      (!scenes.scenes.length ? "scenes.empty" : CAMERA_STATUS[camera.health] ?? (!camera.enabled ? "scenes.cameraOff" : null));
    setText(status, sceneStatus ? t(sceneStatus) : "");
    status.hidden = !sceneStatus;

    for (const [id, card] of this.#cards) {
      for (const control of card.controls) this.#renderControl(control, id, outputs, locked);
      setText(card.badge, t("scenes.onVirtualCamera"));
    }
  }

  #renderControl({ output, button, label }, id, outputs, locked) {
    const route = outputs[output.field];
    const applied = route.appliedSceneId === id && route.enabled !== false;
    const switching = !applied && route.desiredSceneId === id && route.enabled !== false;
    button.setAttribute("aria-disabled", String(locked || !route.canSelect));
    button.dataset.state = applied ? "applied" : switching ? "desired" : "idle";
    button.setAttribute("aria-pressed", String(applied));
    if (switching) button.setAttribute("aria-describedby", "scenes-selection-pending");
    else button.removeAttribute("aria-describedby");
    const name = t(output.label);
    setText(label, name);
    button.setAttribute("aria-label", t("scenes.selectForOutput", { output: name, scene: this.#names.get(id) }));
  }

  #closeOutputs(restoreFocus = false) {
    if (!this.#outputs.open) return;
    this.#outputs.open = false;
    if (restoreFocus) this.#outputsTrigger.focus();
  }

  #toggleCamera() {
    const { scenes, serverInstanceId } = this.#state;
    const enabled = !scenes.outputs.virtualCamera.enabled;
    const command = { type: "set_virtual_camera", enabled };
    const confirmStop = !enabled && needsStopConfirmation(scenes.recording);
    if (!canSendSceneCommand(this.#state, { ...command, confirmStop })) return;
    this.#closeOutputs(true);
    if (confirmStop) {
      this.#confirmation = { serverInstanceId, contextId: scenes.contextId, recording: scenes.recording };
      this.#dialog.showModal();
    } else {
      this.#send(command);
    }
  }

  #confirmationIsCurrent() {
    const { scenes, serverInstanceId } = this.#state;
    const confirmation = this.#confirmation;
    return Boolean(confirmation && scenes && confirmation.serverInstanceId === serverInstanceId &&
      confirmation.contextId === scenes.contextId && confirmation.recording.status === scenes.recording.status &&
      confirmation.recording.startedAtEpochMs === scenes.recording.startedAtEpochMs &&
      canSendSceneCommand(this.#state, { type: "set_virtual_camera", enabled: false, confirmStop: true }));
  }

  #updateClock() {
    window.clearTimeout(this.#clockTimer);
    const clock = byId("scenes-recording-time");
    const recording = this.#state?.scenes?.recording;
    const elapsedAtSnapshot = recording?.elapsedMs;
    const visible = !this.#panel.hidden && !document.hidden && Number.isFinite(elapsedAtSnapshot) &&
      ["recording", "stopping"].includes(recording.status);
    clock.hidden = !visible;
    if (!visible) return;
    const elapsed = Math.max(0, elapsedAtSnapshot + performance.now() - this.#state.scenesReceivedAt);
    setText(clock, formatDuration(elapsed).padStart(5, "0"));
    this.#clockTimer = window.setTimeout(() => this.#updateClock(), 1000 - elapsed % 1000);
  }
}
