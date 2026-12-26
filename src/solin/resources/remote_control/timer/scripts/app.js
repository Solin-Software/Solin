import {
  ApiError,
  EventStream,
  RemoteApi,
  newUuid,
} from "../../shared/scripts/api.js";
import { announce, byId, setUiIcon, showToast } from "../../shared/scripts/dom.js";
import {
  applyLocalization,
  initializeLocalization,
  t,
} from "../../shared/scripts/i18n.js";
import { setupPwa } from "../../shared/scripts/pwa.js";
import { Renderer } from "./renderer.js";
import { ScheduleTimingEditor } from "./schedule-editor.js";
import { ScheduleOrganizer } from "./schedule-organizer.js";
import { ScheduleWorkspace } from "./schedule-workspace.js";
import {
  Store,
  applyAuthenticatedBootstrap,
  applyHeartbeatClock,
  applyPublicBootstrap,
  createInitialState,
  isStoppedTimerPart,
  normalizeLiveSnapshot,
  normalizeProfile,
  normalizeScheduleSnapshot,
  nextTimerPart,
  selectedTimerPart,
  timerContextChange,
} from "./state.js";
import { ScreenWakeLock } from "./wake-lock.js";

const HUD_AUTOHIDE_MS = 4_000;
const LIVE_TICK_INTERVAL_MS = 250;
const PROFILE_RETRY_INITIAL_MS = 750;
const PROFILE_RETRY_MAX_MS = 30_000;

const SCHEDULE_BOUND_COMMANDS = new Set([
  "start_part",
  "reset_part",
  "adjust_part",
  "edit_part",
  "set_section_count",
  "set_pacing_mode",
  "create_custom_schedule",
  "select_custom_schedule",
  "select_meeting_schedule",
]);
const inflightCommandKeys = new Map();

let api = new RemoteApi();
const PUBLIC_WS_PATH = `${api.apiRoot}/ws/public`;
const AUTH_WS_PATH = `${api.apiRoot}/ws`;
const pwa = setupPwa({
  onInstallAvailable: (available) => {
    byId("stage-install-button").hidden = !available;
    byId("control-install-button").hidden = !available;
  },
  onInstalled: () => showToast(t("notification.installed"), "success"),
  onError: () => {
    // Progressive PWA install; timer display and remote control stay functional.
  },
});

await initializeLocalization({
  sourceCatalogUrl: new URL("../messages.en.json", import.meta.url),
});

const store = new Store();
const renderer = new Renderer();
const wakeLock = new ScreenWakeLock();
const organizer = new ScheduleOrganizer({
  store,
  save: (fields) => sendTimerCommand(
    { ...fields, type: "replace_custom_schedule_entries" }, { inline: true, sync: true }),
});
const editor = new ScheduleTimingEditor({
  saveTiming: ({ timing, ...context }) => sendTimerCommand(
    { ...context, ...timing, type: "replace_custom_timing_settings" }, { inline: true, sync: true }),
});
const workspace = new ScheduleWorkspace({
  store,
  send: (command, options) => sendTimerCommand(command, { ...options, sync: true }),
  loadCatalog: loadCustomCatalog,
  editor,
  organizer,
});

let recoveryPromise = null;
let recoveryTimer = 0;
let hudHideTimer = 0;
let unavailableProfile = null;

const eventStream = new EventStream({
  wsPath: PUBLIC_WS_PATH,
  onEvent: handleRemoteEvent,
  onStatus: handleConnectionStatus,
});

store.subscribe((state, previous) => {
  renderer.render(state, previous);
  const keepAwake =
    state.view === "stage" ||
    (state.view === "control" && state.live.active && state.live.state === "running");
  wakeLock.setDesired(keepAwake);
  workspace.sync(state, previous);
  organizer.sync(state, previous);
});

bindStaticEvents();
startLiveTicker();
armStageHudAutohide();
void recover({ initial: true });

function startLiveTicker() {
  window.setInterval(() => {
    if (document.hidden) return;
    renderer.renderLiveFrame(store.state, performance.now());
  }, LIVE_TICK_INTERVAL_MS);
}

function bindStaticEvents() {
  byId("export-pdf-button").addEventListener("click", exportSchedulePdf);
  const stageView = byId("stage-view");
  const stageHud = byId("stage-hud");

  stageView.addEventListener("click", (event) => {
    if (unavailableProfile) return;
    if (stageHud.contains(event.target)) {
      armStageHudAutohide();
      return;
    }
    if (store.state.hudVisible) {
      clearStageHudAutohide();
      store.update({ hudVisible: false });
    } else {
      revealStageHud();
    }
  });

  stageView.addEventListener("pointermove", (event) => {
    if (event.pointerType === "mouse") {
      revealStageHud();
    }
  });

  stageHud.addEventListener("focusin", () => {
    clearStageHudAutohide();
    if (!store.state.hudVisible) {
      store.update({ hudVisible: true });
    }
  });

  stageHud.addEventListener("focusout", (event) => {
    if (!stageHud.contains(event.relatedTarget)) {
      armStageHudAutohide();
    }
  });

  byId("stage-signin-button").addEventListener("click", () => {
    if (!store.state.controlAvailable) return;
    clearStageHudAutohide();
    byId("login-error").hidden = true;
    store.update({ loginModalOpen: true, hudVisible: true });
  });

  byId("stage-control-button").addEventListener("click", () => {
    enterControlWorkspace();
  });

  byId("stage-install-button").addEventListener("click", () => pwa.install());
  byId("control-install-button").addEventListener("click", () => pwa.install());

  byId("stage-fullscreen-button").addEventListener("click", () => {
    void toggleBrowserFullscreen();
  });

  for (const eventName of ["fullscreenchange", "webkitfullscreenchange"]) {
    document.addEventListener(eventName, () => {
      renderer.invalidateStage();
      renderer.render(store.state, store.state);
    });
  }

  byId("control-stage-button").addEventListener("click", enterStageView);
  byId("sticky-expand-button").addEventListener("click", () => enterStageView());
  byId("sticky-scroll-top").addEventListener("click", () => scrollWorkspaceToTop());

  byId("login-close").addEventListener("click", () => closeLoginModal());
  byId("login-modal").addEventListener("click", (event) => {
    if (event.target === event.currentTarget) {
      closeLoginModal();
    }
  });

  byId("login-form").addEventListener("submit", handleLogin);
  byId("toggle-password").addEventListener("click", togglePasswordVisibility);
  byId("logout-button").addEventListener("click", handleLogout);
  byId("retry-connection").addEventListener("click", () => void recover());

  const nudgeActivePart = (deltaSeconds) => {
    const partId = store.state.live.activePartId;
    if (partId) {
      void sendTimerCommand({ type: "adjust_part", partId, deltaSeconds });
    }
  };
  const stopActivePart = () => {
    void sendTimerCommand({
      type: "stop_part",
      partId: store.state.live.activePartId,
    });
  };

  byId("hero-minus-second").addEventListener("click", () => nudgeActivePart(-1));
  byId("hero-plus-second").addEventListener("click", () => nudgeActivePart(1));
  byId("hero-stop-button").addEventListener("click", stopActivePart);

  byId("sticky-minus-second").addEventListener("click", () => nudgeActivePart(-1));
  byId("sticky-plus-second").addEventListener("click", () => nudgeActivePart(1));
  byId("sticky-stop-button").addEventListener("click", stopActivePart);

  bindTimerWorkspace();
  setupStickyHeroObserver();

  byId("meeting-midweek").addEventListener("click", () => {
    if (store.state.schedule.meetingType !== "midweek") {
      void sendTimerCommand({ type: "set_meeting_type", meetingType: "midweek" });
    }
  });

  byId("meeting-weekend").addEventListener("click", () => {
    if (store.state.schedule.meetingType !== "weekend") {
      void sendTimerCommand({ type: "set_meeting_type", meetingType: "weekend" });
    }
  });

  byId("week-prev").addEventListener("click", () => {
    void sendTimerCommand({ type: "navigate_week", target: "previous" });
  });

  byId("week-next").addEventListener("click", () => {
    void sendTimerCommand({ type: "navigate_week", target: "next" });
  });

  byId("week-current").addEventListener("click", () => {
    void sendTimerCommand({ type: "navigate_week", target: "current" });
  });

  byId("schedule-list").addEventListener("click", handleScheduleClick);

  window.addEventListener("keydown", handleGlobalKeydown);
  window.addEventListener("offline", () => handleConnectionStatus("offline"));
  window.addEventListener("online", () => void recover());
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) {
      renderer.renderLiveFrame(store.state, performance.now());
      if (store.state.connection !== "online") {
        void recover();
      }
    }
  });
}

function activeModalContainer() {
  if (store.state.loginModalOpen && store.state.controlAvailable) {
    return byId("login-modal");
  }
  return document.querySelector('#stage-hand-alert-card[aria-modal="true"]');
}

function handleGlobalKeydown(event) {
  if (document.querySelector("dialog[open]")) return;
  const modal = activeModalContainer();
  if (event.key === "Tab") {
    if (modal && !modal.hidden) {
      const focusable = Array.from(
        modal.querySelectorAll(
          'button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), a[href], [tabindex]:not([tabindex="-1"])',
        ),
      ).filter((element) => !element.hidden && element.offsetParent !== null);
      if (focusable.length > 0) {
        const first = focusable[0];
        const last = focusable[focusable.length - 1];
        if (event.shiftKey && (document.activeElement === first || !modal.contains(document.activeElement))) {
          event.preventDefault();
          last.focus();
        } else if (!event.shiftKey && (document.activeElement === last || !modal.contains(document.activeElement))) {
          event.preventDefault();
          first.focus();
        }
      }
      return;
    }
  }

  if (event.key === "Escape") {
    if (store.state.loginModalOpen) {
      event.preventDefault();
      closeLoginModal();
      return;
    }
    if (store.state.view === "stage" && !store.state.hudVisible) {
      revealStageHud();
    }
    return;
  }

  if (
    store.state.view === "stage" &&
    !modal &&
    !store.state.hudVisible &&
    (event.key === " " || event.key === "Enter")
  ) {
    const tag = document.activeElement?.tagName ?? "";
    if (tag !== "BUTTON" && tag !== "A" && tag !== "INPUT") {
      event.preventDefault();
      revealStageHud();
    }
  }
}

function revealStageHud() {
  if (!store.state.hudVisible) {
    store.update({ hudVisible: true });
  }
  armStageHudAutohide();
}

function armStageHudAutohide() {
  clearStageHudAutohide();
  if (unavailableProfile) return;
  hudHideTimer = window.setTimeout(() => {
    const hud = byId("stage-hud");
    if (
      store.state.view === "stage" &&
      !store.state.loginModalOpen &&
      !hud.contains(document.activeElement)
    ) {
      store.update({ hudVisible: false });
    }
  }, HUD_AUTOHIDE_MS);
}

function clearStageHudAutohide() {
  window.clearTimeout(hudHideTimer);
  hudHideTimer = 0;
}

function enterStageView() {
  store.update({
    view: "stage",
    hudVisible: true,
    heroStuck: false,

  });
  renderer.invalidateStage();
  byId("stage-view").focus({ preventScroll: true });
  armStageHudAutohide();
}

function enterControlWorkspace() {
  if (!store.state.authenticated || !store.state.controlAvailable) return;
  clearStageHudAutohide();
  store.update({ view: "control", loginModalOpen: false });
  byId("control-stage-button").focus({ preventScroll: true });
  window.requestAnimationFrame(syncStickyHeroState);
}

let heroIntersecting = true;

function setupStickyHeroObserver() {
  const workspace = byId("main-content");
  const heroCard = byId("hero-card");

  if (typeof IntersectionObserver === "function") {
    const observer = new IntersectionObserver(
      (entries) => {
        for (const entry of entries) {
          if (entry.target === heroCard) {
            heroIntersecting = entry.isIntersecting;
          }
        }
        syncStickyHeroState();
      },
      {
        root: workspace,
        threshold: 0.08,
      },
    );
    observer.observe(heroCard);
  }

  let scrollTicking = false;
  workspace.addEventListener(
    "scroll",
    () => {
      if (scrollTicking) return;
      scrollTicking = true;
      window.requestAnimationFrame(() => {
        scrollTicking = false;
        syncStickyHeroState();
      });
    },
    { passive: true },
  );
}

function syncStickyHeroState() {
  const workspace = byId("main-content");
  const heroCard = byId("hero-card");
  if (store.state.view !== "control") {
    if (store.state.heroStuck) {
      store.update({ heroStuck: false });
    }
    return;
  }
  const thresholdPx = Math.max(48, heroCard.offsetHeight * 0.72);
  const scrolledPast =
    typeof IntersectionObserver === "function"
      ? !heroIntersecting && workspace.scrollTop > 40
      : workspace.scrollTop > thresholdPx;
  if (scrolledPast !== store.state.heroStuck) {
    store.update({ heroStuck: scrolledPast });
  }
}

function scrollWorkspaceToTop() {
  const workspace = byId("main-content");
  const prefersReduced = window.matchMedia?.(
    "(prefers-reduced-motion: reduce)",
  ).matches;
  workspace.scrollTo({
    top: 0,
    behavior: prefersReduced ? "auto" : "smooth",
  });
}

function closeLoginModal() {
  byId("login-form").elements.staySignedIn.checked = false;
  store.update({ loginModalOpen: false });
  armStageHudAutohide();
  window.setTimeout(() => byId("stage-signin-button")?.focus(), 0);
}

async function toggleBrowserFullscreen() {
  try {
    const activeElement =
      document.fullscreenElement || document.webkitFullscreenElement;
    if (activeElement) {
      if (document.exitFullscreen) {
        await document.exitFullscreen();
      } else if (document.webkitExitFullscreen) {
        document.webkitExitFullscreen();
      }
    } else {
      const root = document.documentElement;
      if (root.requestFullscreen) {
        await root.requestFullscreen();
      } else if (root.webkitRequestFullscreen) {
        root.webkitRequestFullscreen();
      }
    }
  } catch {
    // Fullscreen requests can be declined by browser policy; stage view still fills viewport.
  }
}

function togglePasswordVisibility() {
  const input = byId("password");
  const button = byId("toggle-password");
  const visible = input.type === "text";
  input.type = visible ? "password" : "text";
  button.setAttribute("aria-pressed", String(!visible));
  const label = visible ? t("login.showPassword") : t("login.hidePassword");
  button.setAttribute("aria-label", label);
  setUiIcon("toggle-password", visible ? "eye" : "eye-off");
}

function setLoginBusy(busy) {
  document.getElementById("login-form").elements.staySignedIn.disabled = busy;
  const button = byId("login-submit");
  button.disabled = busy;
  button.querySelector(".button-label").textContent = busy
    ? t("login.signingIn")
    : t("login.signIn");
  button.querySelector(".button-spinner").hidden = !busy;
}

async function handleLogin(event) {
  event.preventDefault();
  const form = event.currentTarget;
  const username = form.elements.username.value.trim();
  const password = form.elements.password.value;
  const errorNode = byId("login-error");
  errorNode.hidden = true;

  if (!username || !password) {
    errorNode.textContent = t("login.required");
    errorNode.hidden = false;
    (!username ? form.elements.username : form.elements.password).focus();
    return;
  }

  setLoginBusy(true);
  const loginApi = api;
  try {
    const loginPayload = await loginApi.login(username, password, form.elements.staySignedIn.checked);
    if (loginApi !== api) return;
    form.elements.password.value = "";
    form.elements.staySignedIn.checked = false;
    applyLocalization(loginPayload.profile);
    applyAuthenticatedBootstrap(store, loginPayload, { targetView: "control" });
    connectWebSocket(AUTH_WS_PATH);
    showToast(t("login.success"), "success");
  } catch (error) {
    if (loginApi !== api) return;
    errorNode.textContent = loginErrorMessage(error);
    errorNode.hidden = false;
    announce(errorNode.textContent);
  } finally {
    setLoginBusy(false);
  }
}

function loginErrorMessage(error) {
  if (error instanceof ApiError) {
    if (error.status === 401) return t("login.invalidCredentials");
    if (error.status === 429) return t("login.rateLimited");
    if (error.status === 403) return t("api.forbidden");
    return error.message;
  }
  return t("login.failed");
}

async function handleLogout() {
  const logoutBtn = byId("logout-button");
  const logoutApi = api;
  logoutBtn.disabled = true;
  eventStream.close();
  try {
    await logoutApi.logout();
  } catch (error) {
    if (logoutApi !== api) return;
    if (!(error instanceof ApiError && error.status === 401)) {
      showToast(t("logout.failed"), "error");
      void recover();
      return;
    }
  } finally {
    logoutBtn.disabled = false;
  }
  if (logoutApi === api) downgradeToPublicStage({ reason: "local_logout", notify: true });
}

function resetSessionConnection() {
  clearScheduledRecovery();
  eventStream.close();
  api.clearSecrets();
  inflightCommandKeys.clear();
  // In-flight requests belong to the session that issued them.
  api = new RemoteApi();
}

function downgradeToPublicStage({ reason = "", notify = false } = {}) {
  resetSessionConnection();
  store.update((current) => ({
    view: "stage",
    authenticated: false,
    loginModalOpen: false,

    hudVisible: true,
    live: { ...current.live, handAlert: null },
    schedule: normalizeScheduleSnapshot(null),
    scheduleRevision: 0,
    exportingPdf: false,
    selectedPartId: "",
    adjustOpen: false,
    browsingSchedules: false,
    catalog: { status: "idle", schedules: [] },
  }));
  armStageHudAutohide();
  connectWebSocket(PUBLIC_WS_PATH);

  if (notify) {
    const message = sessionEndMessage(reason);
    showToast(message, reason === "local_logout" ? "info" : "error");
    announce(message);
  }
}

function sessionEndMessage(reason) {
  if (reason === "local_logout") return t("notification.localSessionEnded");
  if (reason === "revoked_device") return t("session.disconnectedDevice");
  if (reason === "revoked_all") return t("session.disconnectedAll");
  if (reason === "signed_in_again") return t("session.signedInAgain");
  return t("login.sessionExpired");
}

function connectWebSocket(targetPath) {
  if (eventStream.wsPath !== targetPath) {
    eventStream.close();
    eventStream.setWsPath(targetPath);
  }
  eventStream.connect({ immediate: true });
}

function markProfileUnavailable() {
  if (unavailableProfile) return;
  const { view, loginModalOpen } = store.state;
  unavailableProfile = { view, retryDelay: PROFILE_RETRY_INITIAL_MS };
  resetSessionConnection();
  clearStageHudAutohide();
  organizer.close({ force: true });
  byId("password").value = "";
  byId("login-form").elements.staySignedIn.checked = false;
  store.update({
    ...createInitialState(),
    view: "stage",
    connection: navigator.onLine ? "reconnecting" : "offline",
    controlAvailable: false,
  });
  if (view === "control" || loginModalOpen) byId("stage-view").focus({ preventScroll: true });
}

async function recover({ initial = false, keepSocket = false } = {}) {
  if (unavailableProfile && navigator.onLine && store.state.connection === "offline") {
    store.update({ connection: "reconnecting" });
  }
  if (recoveryPromise) return recoveryPromise;
  clearScheduledRecovery();
  recoveryPromise = doRecover({ initial, keepSocket }).finally(() => {
    recoveryPromise = null;
    if (unavailableProfile && navigator.onLine) {
      const { retryDelay } = unavailableProfile;
      unavailableProfile.retryDelay = Math.min(PROFILE_RETRY_MAX_MS, 2 * retryDelay);
      scheduleRecovery({ delay: retryDelay });
    }
  });
  return recoveryPromise;
}

async function doRecover({ initial, keepSocket }) {
  if (!navigator.onLine) {
    store.update((current) => ({
      view: current.view === "boot" ? "stage" : current.view,
      ...connectionPatch(current, "offline"),
    }));
    return false;
  }

  if (!initial && !keepSocket && !unavailableProfile) {
    store.update({ connection: "connecting" });
  }

  const recoveryApi = api;
  const profileRecovery = unavailableProfile;
  // The existing WebSocket may have delivered a newer snapshot during a probe.
  const obsolete = () => recoveryApi !== api || (keepSocket && store.state.connection === "online");
  const connectRecoveredSocket = (path) => {
    if (profileRecovery) {
      unavailableProfile = null;
      armStageHudAutohide();
    }
    if (!keepSocket || profileRecovery || eventStream.wsPath !== path) connectWebSocket(path);
  };
  try {
    const publicPayload = await recoveryApi.publicBootstrap();
    if (obsolete() || !navigator.onLine) return false;
    if (store.state.authenticated && !(publicPayload.authenticated && publicPayload.controlAvailable)) {
      downgradeToPublicStage({ reason: "expired", notify: true });
      return true;
    }
    if (!profileRecovery) {
      applyLocalization(publicPayload.profile);
      applyPublicBootstrap(store, publicPayload, { preserveView: !initial });
    }

    if (publicPayload.authenticated && publicPayload.controlAvailable) {
      try {
        const authPayload = await recoveryApi.bootstrap();
        if (obsolete() || !navigator.onLine) return false;
        applyLocalization(authPayload.profile);
        const view = profileRecovery?.view ?? store.state.view;
        const targetView = !initial && view === "control" ? "control" : "stage";
        applyAuthenticatedBootstrap(store, authPayload, { targetView });
        connectRecoveredSocket(AUTH_WS_PATH);
        return true;
      } catch (authError) {
        if (obsolete()) return false;
        if (!(authError instanceof ApiError && authError.status === 401)) {
          throw authError;
        }
        if (!profileRecovery) {
          downgradeToPublicStage({ reason: "expired", notify: true });
          return true;
        }
      }
    }

    if (profileRecovery) {
      applyLocalization(publicPayload.profile);
      applyPublicBootstrap(store, publicPayload);
    }
    connectRecoveredSocket(PUBLIC_WS_PATH);
    return true;
  } catch (error) {
    if (obsolete()) return false;
    if (error instanceof ApiError && error.status === 404) {
      markProfileUnavailable();
      return false;
    }
    if (profileRecovery) return false;
    store.update((current) => ({
      view: current.view === "boot" ? "stage" : current.view,
      ...connectionPatch(current, navigator.onLine ? "reconnecting" : "offline"),
    }));
    if (initial) {
      connectWebSocket(PUBLIC_WS_PATH);
    } else if (error instanceof Error && error.message) {
      announce(error.message);
    } else {
      announce(t("connection.failure"));
    }
    return false;
  }
}

function handleConnectionStatus(status) {
  if (status === "unauthorized") {
    if (store.state.authenticated) {
      downgradeToPublicStage({ reason: "expired", notify: true });
    } else {
      connectWebSocket(PUBLIC_WS_PATH);
    }
    return;
  }
  if (status === "authentication-check") {
    // A rejected handshake does not expose its HTTP status to the browser.
    scheduleRecovery({ keepSocket: true });
    return;
  }
  store.update((current) => connectionPatch(current, status));
}

function connectionPatch(current, connection) {
  if (connection === "offline" || connection === "reconnecting") {
    return { connection, live: { ...current.live, handAlert: null } };
  }
  return { connection };
}

function scheduleRecovery({ delay = 180, keepSocket = false } = {}) {
  if (recoveryTimer) return;
  recoveryTimer = window.setTimeout(() => {
    recoveryTimer = 0;
    void recover({ keepSocket });
  }, delay);
}

function clearScheduledRecovery() {
  window.clearTimeout(recoveryTimer);
  recoveryTimer = 0;
}

function handleRemoteEvent(event) {
  if (!event || typeof event !== "object") return;

  if (event.type === "session.revoked") {
    downgradeToPublicStage({
      reason: String(event.payload?.reason ?? ""),
      notify: true,
    });
    return;
  }

  if (!navigator.onLine) return;

  const nextInstanceId = String(event.serverInstanceId ?? "");
  if (
    nextInstanceId &&
    store.state.serverInstanceId &&
    nextInstanceId !== store.state.serverInstanceId
  ) {
    scheduleRecovery();
    return;
  }

  const nextSequence = Number(event.sequence);
  if (event.type === "public.snapshot") {
    const live = normalizeLiveSnapshot(event.payload?.live);
    const profile = normalizeProfile(event.payload?.profile);
    applyLocalization(event.payload?.profile);
    store.update((current) => ({
      connection: "online",
      serverInstanceId: nextInstanceId || current.serverInstanceId,
      eventSequence: Number.isFinite(nextSequence) ? nextSequence : current.eventSequence,
      controlAvailable: Boolean(
        event.payload?.controlAvailable ?? current.controlAvailable,
      ),
      liveRevision: live.liveRevision,
      liveAnchorMonotonicMs: performance.now(),
      profile,
      live,
    }));
    return;
  }

  if (event.type === "session.snapshot") {
    if (!store.state.authenticated) return;
    const live = normalizeLiveSnapshot(event.payload?.live);
    const schedule = normalizeScheduleSnapshot(event.payload?.schedule);
    const profile = normalizeProfile(event.payload?.profile);
    applyLocalization(event.payload?.profile);
    store.update((current) => ({
      connection: "online",
      serverInstanceId: nextInstanceId || current.serverInstanceId,
      eventSequence: Number.isFinite(nextSequence) ? nextSequence : current.eventSequence,
      controlAvailable: Boolean(
        event.payload?.controlAvailable ?? current.controlAvailable,
      ),
      liveRevision: live.liveRevision,
      scheduleRevision: schedule.scheduleRevision,
      liveAnchorMonotonicMs: performance.now(),

      ...timerContextChange(current, schedule),
      profile,
      live,
      schedule,
    }));
    return;
  }

  if (Number.isFinite(nextSequence) && store.state.eventSequence > 0) {
    if (nextSequence > store.state.eventSequence + 1) {
      scheduleRecovery();
      return;
    }
    if (nextSequence < store.state.eventSequence) {
      return;
    }
  }

  if (event.type === "heartbeat") {
    if (Number.isFinite(nextSequence)) {
      store.update({ eventSequence: nextSequence, connection: "online" });
    }
    applyHeartbeatClock(store, event);
    return;
  }

  if (event.type === "timer.live") {
    const live = normalizeLiveSnapshot(event.payload);
    store.update((current) => {
      if (live.liveRevision < current.liveRevision) {
        return {
          connection: "online",
          eventSequence: Number.isFinite(nextSequence) ? nextSequence : current.eventSequence,
        };
      }
      return {
        connection: "online",
        eventSequence: Number.isFinite(nextSequence) ? nextSequence : current.eventSequence,
        liveRevision: live.liveRevision,
        liveAnchorMonotonicMs: performance.now(),
        adjustOpen: live.state === "running" && live.activePartId === current.live.activePartId && current.adjustOpen,
        selectedPartId: live.state === "running" ? live.activePartId : current.selectedPartId,
        live,
      };
    });
    return;
  }

  if (event.type === "timer.schedule") {
    if (!store.state.authenticated) return;
    const schedule = normalizeScheduleSnapshot(event.payload);
    store.update((current) => {
      if (schedule.scheduleRevision < current.scheduleRevision) {
        return {
          connection: "online",
          eventSequence: Number.isFinite(nextSequence) ? nextSequence : current.eventSequence,
        };
      }
      return {
        connection: "online",
        eventSequence: Number.isFinite(nextSequence) ? nextSequence : current.eventSequence,
        scheduleRevision: schedule.scheduleRevision,

        ...timerContextChange(current, schedule),
        schedule,
      };
    });
    return;
  }

  if (event.type === "profile.snapshot") {
    applyLocalization(event.payload);
    const profile = normalizeProfile(event.payload);
    const controlAvailable = Boolean(
      event.payload?.controlAvailable ?? store.state.controlAvailable,
    );
    if (!controlAvailable && store.state.authenticated) {
      store.update({ profile, controlAvailable: false });
      downgradeToPublicStage({ reason: "revoked_all", notify: true });
      return;
    }
    store.update({
      profile,
      controlAvailable,
      eventSequence: Number.isFinite(nextSequence)
        ? nextSequence
        : store.state.eventSequence,
    });
  }
}


function bindTimerWorkspace() {
  const selected = () => selectedTimerPart(store.state);
  const startSelected = () => {
    const part = selected();
    if (!part) return;
    if (isStoppedTimerPart(store.state, part)) workspace.confirmPartResultAction(part, { restart: true });
    else void sendTimerCommand({ type: "start_part", partId: part.id });
  };
  byId("hero-start-button").addEventListener("click", startSelected);
  byId("sticky-start-button").addEventListener("click", startSelected);
  byId("hero-reset-button").addEventListener("click", () => {
    const part = selected();
    if (isStoppedTimerPart(store.state, part)) workspace.confirmPartResultAction(part);
  });
  byId("hero-edit-button").addEventListener("click", () => {
    const part = selected();
    if (part) workspace.editPart(part);
  });
  byId("hero-adjust-button").addEventListener("click", () => {
    store.update((state) => ({ adjustOpen: !state.adjustOpen }));
  });
  byId("hero-next-button").addEventListener("click", () => {
    const next = nextTimerPart(store.state);
    if (next) void sendTimerCommand({ type: "start_part", partId: next.id });
  });
}

async function loadCustomCatalog() {
  const catalogApi = api;
  try {
    const catalog = await catalogApi.get("/custom-schedules");
    if (catalogApi !== api || !store.state.authenticated || !Array.isArray(catalog?.schedules)) {
      throw new Error(t("workspace.catalogFailed"));
    }
    return catalog.schedules;
  } catch (error) {
    if (catalogApi === api && error instanceof ApiError && error.status === 401) {
      downgradeToPublicStage({ reason: "expired", notify: true });
    }
    throw error;
  }
}

function handleScheduleClick(event) {
  const button = event.target.closest("button[data-action]");
  if (!button || button.disabled || store.state.live.state === "running") return;
  const { action, partId, section, count } = button.dataset;
  if (action === "select-part") {
    store.update({ selectedPartId: partId, adjustOpen: false });
  } else if (action === "section-count") {
    void sendTimerCommand({ type: "set_section_count", section, count: Number(count) });
  }
}

async function exportSchedulePdf() {
  const downloadApi = api;
  const { scheduleRevision, serverInstanceId } = store.state;
  const isCurrent = () => downloadApi === api && store.state.authenticated &&
    serverInstanceId === store.state.serverInstanceId;

  store.update({ exportingPdf: true });
  try {
    const { blob, filename } = await downloadApi.getPdf(`/schedule.pdf?scheduleRevision=${scheduleRevision}`);
    if (!isCurrent()) return;
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = filename;
    document.body.append(link);
    link.click();
    link.remove();
    window.setTimeout(() => URL.revokeObjectURL(url), 30_000);
  } catch (error) {
    if (!isCurrent()) return;
    if (error instanceof ApiError && error.status === 401) {
      downgradeToPublicStage({ reason: "expired", notify: true });
    } else if (error instanceof ApiError && error.status === 409) {
      await refreshScheduleOnly();
      if (isCurrent()) showToast(t("command.stateChanged"), "info");
    } else {
      showToast(t("workspace.exportFailed"), "error");
    }
  } finally {
    if (downloadApi === api) store.update({ exportingPdf: false });
  }
}

async function refreshScheduleOnly() {
  const scheduleApi = api;
  const { serverInstanceId, profile } = store.state;
  try {
    const schedulePayload = await scheduleApi.schedule();
    if (scheduleApi !== api || !store.state.authenticated || serverInstanceId !== store.state.serverInstanceId ||
        profile.id !== store.state.profile.id) return;
    const schedule = normalizeScheduleSnapshot(schedulePayload);
    store.update((current) => {
      if (schedule.scheduleRevision < current.scheduleRevision) {
        return {};
      }
      return {
        scheduleRevision: schedule.scheduleRevision,

        ...timerContextChange(current, schedule),
        schedule,
      };
    });
  } catch (error) {
    if (scheduleApi === api && error instanceof ApiError && error.status === 401) {
      downgradeToPublicStage({ reason: "expired", notify: true });
    }
  }
}

function commandDedupeKey(commandFields) {
  if (commandFields.type === "adjust_part" && Math.abs(commandFields.deltaSeconds) === 1) {
    return null;
  }
  return `${commandFields.type}:${commandFields.partId ?? commandFields.scheduleId ?? commandFields.section ?? commandFields.meetingType ?? commandFields.target ?? ""}`;
}


async function postCommandWithCsrfRecovery(commandApi, envelope) {
  try {
    return await commandApi.command(envelope);
  } catch (error) {
    if (!(error instanceof ApiError) || error.status !== 403 || commandApi !== api) throw error;
    const recovered = await recover();
    if (commandApi !== api || !store.state.authenticated) return null;
    if (!recovered) {
      throw new ApiError(t("command.sessionConfirmFailed"), {
        status: 403,
        code: "csrf_recovery_failed",
      });
    }
    return commandApi.command(envelope);
  }
}

async function sendTimerCommand(commandFields, { inline = false, sync = false } = {}) {
  const fail = (code, message, tone = "error") => {
    if (!inline && code !== "expired" && code !== "command_in_progress") showToast(message, tone);
    return { ok: false, error: { code, message } };
  };
  if (!store.state.authenticated || !store.state.controlAvailable) {
    return fail("expired", t("login.sessionExpired"));
  }
  const commandApi = api;
  const { serverInstanceId, profile } = store.state;
  const dedupeKey = commandDedupeKey(commandFields);
  if (dedupeKey && inflightCommandKeys.has(dedupeKey)) {
    return fail("command_in_progress", t("command.inProgress"));
  }
  const envelope = { commandId: newUuid(), ...commandFields };
  if (SCHEDULE_BOUND_COMMANDS.has(envelope.type)) {
    envelope.scheduleRevision ??= store.state.scheduleRevision;
  }
  if (dedupeKey) inflightCommandKeys.set(dedupeKey, envelope.commandId);
  const isCurrent = () => commandApi === api && store.state.authenticated &&
    serverInstanceId === store.state.serverInstanceId && profile.id === store.state.profile.id;
  try {
    const result = await postCommandWithCsrfRecovery(commandApi, envelope);
    if (!isCurrent() || !result) return fail("expired", t("login.sessionExpired"));
    if (result.ok) {
      if (sync && store.state.scheduleRevision < result.scheduleRevision) await refreshScheduleOnly();
      if (!isCurrent()) return fail("expired", t("login.sessionExpired"));
      if (store.state.connection !== "online") void recover();
      return result;
    }

    const code = result.error?.code ?? "failed";
    const labels = {
      schedule_stale: "command.stateChanged",
      blocked: "command.protected",
      not_found: "command.unavailable",
      unavailable: "command.unavailable",
      duration_budget: "command.durationBudget",
      invalid: "command.invalid",
      command_in_progress: "command.inProgress",
    };
    if (["schedule_stale", "not_found", "unavailable"].includes(code)) await refreshScheduleOnly();
    if (!isCurrent()) return fail("expired", t("login.sessionExpired"));
    return fail(code, t(labels[code] ?? "command.notCompleted"), code === "schedule_stale" ? "info" : "error");
  } catch (error) {
    if (!isCurrent()) return fail("expired", t("login.sessionExpired"));
    if (error instanceof ApiError && error.status === 401) {
      downgradeToPublicStage({ reason: "expired", notify: true });
      return fail("expired", t("login.sessionExpired"));
    }
    return fail(error?.code ?? "failed", error instanceof ApiError
      ? error.message || t("command.sendFailed") : t("command.sendFailed"));
  } finally {
    if (inflightCommandKeys.get(dedupeKey) === envelope.commandId) inflightCommandKeys.delete(dedupeKey);
  }
}
