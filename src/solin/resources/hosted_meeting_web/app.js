// Solin hosted meeting — attendee app.
//
// Flow: name + meeting password + how many watch here → POST <base>/api/join → lobby
// (events WebSocket) → admitted with a short-lived Galene token → Galene through the
// hall's <base>/ws proxy. On any drop the page asks the hall for a fresh token and
// reconnects with backoff (immediately when the page becomes visible again); while the
// hall is unreachable it only says "reconnecting" — the meeting has ended only when the
// hall says so. Preparing a part never opens a participant's camera or microphone.
'use strict';

// The page is served at /<code>; every request stays under it.
const API = `${Meeting.base}/api`;
const STORE = `solin-meeting:${Meeting.group}`;
const PROFILE = 'solin-meeting:profile';  // name and count, remembered for the next meeting

const T = JSON.parse(document.body.dataset.texts);
const $ = id => document.getElementById(id);
// Icon-only buttons are named by their tooltip.
function label(el, key) {
  el.setAttribute('aria-label', T[key]);
  el.title = T[key];
}

// ── device identity ───────────────────────────────────────────────────────
function loadDevice() {
  try {
    const saved = JSON.parse(localStorage.getItem(STORE) || 'null');
    if (saved && saved.device && saved.secret) return saved;
  } catch (e) { /* storage unavailable */ }
  return { device: Meeting.randomId(16), secret: Meeting.randomId(24) };
}
const me = loadDevice();
const profile = (() => {
  try { return JSON.parse(localStorage.getItem(PROFILE) || 'null') || {}; } catch (e) { return {}; }
})();
function saveDevice() {
  try {
    localStorage.setItem(STORE, JSON.stringify({ device: me.device, secret: me.secret, joined: !!me.joined }));
    localStorage.setItem(PROFILE, JSON.stringify({ name: profile.name || '', count: profile.count }));
  } catch (e) { /* ignore */ }
}

// ── views ─────────────────────────────────────────────────────────────────
const views = ['name', 'lobby', 'meeting', 'message'];
function show(view) {
  for (const v of views) $(`view-${v}`).hidden = v !== view;
  // In the meeting the name sits at the bottom, above the ⋯, leaving the top to the video.
  $('title').hidden = view === 'meeting';
  $('meeting-title').textContent = $('title').textContent;
}
function message(text, canRejoin = false) {
  $('message-text').textContent = text;
  $('rejoin').hidden = !canRejoin;
  show('message');
}
function connectionNote(text) {
  const el = $('connection');
  el.hidden = !text;
  el.textContent = text || '';
  el.classList.toggle('bad', !!text);
}

// ── state ─────────────────────────────────────────────────────────────────
let sc = null;              // Galene ServerConnection
let finished = false;       // ended / removed: never reconnect
let attempt = 0, retryTimer = null, wantGalene = false;
let present = false, partHolder = false, handRaised = false;
let speakingGrant = '', pendingDone = '';
// A turn's microphone: 'connecting' until the hall hears it, then 'open'; 'finishing' after Done.
let micState = 'connecting', voiceTimer = null;
const HEARD_MARGIN_MS = 500;         // the hall hears us: let its sound settle
const HEARD_FALLBACK_MS = 2000;      // connected, but the hall never confirmed
const FINISH_MS = 1500;              // the last word may still be spoken when Done is tapped
let nextSlot = 0, onStage = false, partRequest = '', partSources = [];
let cameraWanted = false, stageMicWanted = false, cameraAckTimer = null;
let cameraFailure = '', micFailure = '', micAttempt = null, camAttempt = null;
// The hall removes remote voices from the program (echo cancellation): no need to mute.
let hallEchoCancelled = false;
let micStream = null, upMic = null, camStream = null, upCam = null;
let wakeLock = null;

async function post(path, body) {
  const r = await fetch(`${API}/${path}`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  });
  return { ok: r.ok, data: await r.json().catch(() => ({})) };
}
const getToken = () => post('token', { device: me.device, secret: me.secret });

// ── hall events (lobby, admit, moderation) ────────────────────────────────
let events = null, eventsRetry = 0, eventsReady = false;
function openEvents() {
  if (finished) return;
  events = new WebSocket(Meeting.socketUrl('api/events'));
  events.onopen = () => {
    eventsRetry = 0;
    events.send(JSON.stringify({ type: 'auth', device: me.device, secret: me.secret }));
  };
  events.onmessage = e => onHallEvent(JSON.parse(e.data));
  events.onclose = e => {
    events = null;
    eventsReady = false;
    if (e.code === 4401) return finish(T.removed);
    // A published comment is independently revocable on the media socket.
    // Never resume a permission prompt or start a new capture on replay.
    if (!nextSlot && speakingGrant) {
      if (!upMic) finishTurn();
    } else {
      interruptMedia();
    }
    if (!finished) setTimeout(openEvents, Math.min(8000, 500 * 2 ** eventsRetry++));
  };
}
function sendEvent(msg) {
  if (eventsReady && events?.readyState === WebSocket.OPEN) events.send(JSON.stringify(msg));
}

function onHallEvent(m) {
  switch (m.type) {
    case 'hello':
      eventsReady = true;
      hallEchoCancelled = !!m.hall_echo_cancelled;
      if (pendingDone && pendingDone === m.commentGrant) sendEvent({ type: 'done', grant: pendingDone });
      else pendingDone = '';
      if (!nextSlot && speakingGrant && speakingGrant !== m.commentGrant) setLive('');
      if (m.voiceHeard) voiceHeard(m.commentGrant);
      updateSpeakerSound();
      updatePartControls();
      if (!wantGalene && events) checkAdmission(events);
      break;
    case 'admitted': startGalene(m.token); break;
    case 'renamed': profile.name = m.name; saveDevice(); restartGalene(m.token); break;
    case 'removed': finish(T.removed); break;
    case 'ended': finish(T.ended); break;
    case 'called_on':
      if (m.grant && m.grant !== pendingDone) { setLive(m.grant); setHand(false); }
      break;
    case 'voice_heard': voiceHeard(m.grant); break;
    case 'done':
      if (m.grant === pendingDone) pendingDone = '';
      if (m.grant === speakingGrant) setLive('');
      break;
    case 'hand_lowered': setHand(false); break;
    case 'part_holder':
      partHolder = !!m.value;
      if (!partHolder && nextSlot) setAssignment({ value: false });
      updatePartControls();
      updateSpeakerSound();
      break;
    case 'next': setAssignment(m); break;
    case 'camera': acknowledgeCamera(m); break;
    case 'on_stage':
      if (m.request === partRequest && m.slot === nextSlot) setOnStage(!!m.value);
      break;
  }
}

function finish(text) {
  finished = true;
  wantGalene = false;
  clearTimeout(retryTimer);
  cameraWanted = stageMicWanted = false;
  stopMic(); stopCam();
  if (sc) { try { sc.close(); } catch (e) { /* ignore */ } sc = null; }
  if (events) events.close();
  releaseWakeLock();
  message(text);
}

// ── joining ───────────────────────────────────────────────────────────────
// An admission may have happened between the lobby response and the events
// subscription. Check once per subscription, ignoring superseded replies.
async function checkAdmission(socket) {
  try {
    const { data } = await getToken();
    if (finished || wantGalene || socket !== events) return;
    if (data.status === 'admitted') startGalene(data.token);
    else if (data.status === 'ended') finish(T.ended);
    else if (data.status === 'refused') finish(T.removed);
  } catch {
    if (!wantGalene && socket === events) socket.close();
  }
}

// A link may carry the password after '#' (browsers never send that part to a
// server): it is filled in, the field hidden, and the address bar cleaned.
let linkPassword = '';
try { linkPassword = decodeURIComponent(location.hash.slice(1)).trim().slice(0, 32); } catch (e) { /* bad escape */ }
if (location.hash) history.replaceState(null, '', location.pathname + location.search);
function showPasswordField(visible) {
  $('password').hidden = !visible;
  $('password-label').hidden = !visible;
}

// How many watch on this device: 1-20 with − and +, or "already counted" (0) when
// they are counted on another device. null while the typed number is out of range.
const COUNT_MAX = 20;
let count = 1;
function typedCount() {
  const n = Math.round(Number($('count').value));
  return n >= 1 && n <= COUNT_MAX ? n : null;
}
function setCount(value, { keepField = false } = {}) {
  count = value;
  const counted = value === 0;
  if (value > 0 && !keepField) $('count').value = value;
  $('counted').classList.toggle('selected', counted);
  $('counted').setAttribute('aria-pressed', String(counted));
  $('count-stepper').classList.toggle('dim', counted);
  const shown = counted ? null : value;
  $('count-minus').disabled = shown !== null && shown <= 1;
  $('count-plus').disabled = shown !== null && shown >= COUNT_MAX;
}
function stepCount(delta) {
  const from = count > 0 ? count : (typedCount() || 1);
  setCount(Math.max(1, Math.min(COUNT_MAX, count === 0 ? from : from + delta)));
}
$('count-minus').addEventListener('click', () => stepCount(-1));
$('count-plus').addEventListener('click', () => stepCount(1));
$('count').addEventListener('input', () => setCount(typedCount(), { keepField: true }));
$('count').addEventListener('change', () => { if (typedCount() !== null) setCount(typedCount()); });
$('counted').addEventListener('click', () => setCount(count === 0 ? (typedCount() || 1) : 0));

function formError(text) {
  $('form-error').textContent = text || '';
  $('form-error').hidden = !text;
}

async function requestJoin(password) {
  show('lobby');
  connectionNote('');
  let res;
  try {
    res = await post('join', { device: me.device, secret: me.secret, name: profile.name, password, count });
  } catch (e) {
    connectionNote(T.reconnecting);
    setTimeout(() => requestJoin(password), 3000);
    return;
  }
  const s = res.data.status;
  if (s === 'ended') return finish(T.ended);
  if (s === 'refused') {
    if (res.data.reason === 'password') {
      show('name'); showPasswordField(true); formError(T.wrongPassword); $('password').select(); return;
    }
    if (res.data.reason === 'too many attempts') { show('name'); formError(T.tooMany); return; }
    return finish(res.data.reason === 'removed' ? T.removed : T.refused);
  }
  me.joined = true;
  saveDevice();
  openEvents();
  if (s === 'admitted') startGalene(res.data.token);
}

$('name-form').addEventListener('submit', e => {
  e.preventDefault();
  const name = $('name').value.trim();
  const password = $('password').value.trim();
  if (!name) return formError(T.needName);
  if (!password) return formError(T.needPassword);
  if (count === null) return formError(T.needCount);
  formError('');
  profile.name = name;
  profile.count = count;
  saveDevice();
  requestJoin(password);
});
$('rejoin').addEventListener('click', () => location.reload());

// A device that already joined this meeting (a reload, or Solin restarted) goes
// straight back to where it was, without the form.
async function resume() {
  try {
    const res = await getToken();
    const s = res.data.status;
    if (s === 'admitted') { openEvents(); startGalene(res.data.token); return true; }
    if (s === 'lobby') { show('lobby'); openEvents(); return true; }
    if (s === 'ended') { finish(T.ended); return true; }
    if (s === 'refused' && res.data.reason === 'removed') { finish(T.removed); return true; }
  } catch (e) { /* the hall is not answering: show the form */ }
  return false;
}

// ── countdown to the start (subtle; uses the hall's clock, not the phone's) ──
let startsAt = 0, clockOffset = 0;
// The page may use a later choice of the browser. Keep its regional variant (12 or 24 hours).
const PAGE_LANG = document.documentElement.lang;
const LOCALE = navigator.languages.find(l => l.split('-')[0] === PAGE_LANG.split('-')[0]) || PAGE_LANG;
function tickCountdown() {
  const el = $('countdown');
  if (!startsAt || finished) { el.hidden = true; return; }
  const minutes = Math.ceil((startsAt - (Date.now() + clockOffset)) / 60000);
  if (minutes < -1) { el.hidden = true; return; }
  el.hidden = false;
  if (minutes > 60) {
    const at = new Date(startsAt).toLocaleTimeString(LOCALE, { hour: '2-digit', minute: '2-digit' });
    el.textContent = T.startsAt.replace('{t}', at);
  } else {
    el.textContent = minutes > 0 ? T.startsIn.replace('{m}', minutes) : T.startsNow;
  }
}
setInterval(tickCountdown, 15000);

// ── Galene ────────────────────────────────────────────────────────────────
function startGalene(token) {
  if (finished || wantGalene) return;
  wantGalene = true;
  show('meeting');
  connectGalene(token);
}

function restartGalene(token) {
  present = false;
  interruptMedia();
  if (sc) { const old = sc; sc = null; try { old.close(); } catch (e) { /* ignore */ } }
  connectGalene(token);
}

function connectGalene(token) {
  retryTimer = null;
  if (finished || !wantGalene) return;
  connectionNote(T.connecting);
  const conn = new ServerConnection();
  sc = conn;
  conn.onjoined = function (kind, group, perms) {
    if (conn !== sc) return;
    // Galene also emits leave during socket teardown, which is recoverable.
    if (kind === 'leave' && conn.socket?.readyState !== WebSocket.OPEN) return;
    if (kind === 'fail') { conn.close(); return; }
    if (kind === 'join') {
      attempt = 0;
      connectionNote('');
      this.userAction('setdata', this.id, { raisehand: handToken });
      requestMedia();
    }
    setPresent((perms || []).includes('present'));
  };
  conn.ondownstream = function (stream) {
    stream.ondowntrack = (track, transceiver, ms) => attachDown(stream, ms);
    stream.onclose = () => detachDown(stream);
  };
  conn.onusermessage = function (id, dest, username, time, privileged, kind, error, value) {
    if (conn !== sc) return;
    if (kind === 'kicked' && privileged) finish(T.removed);
    if (kind === 'comment-ended' && privileged && !nextSlot && value === speakingGrant) setLive('');
  };
  conn.onclose = function () {
    if (conn !== sc) return;
    sc = null;
    present = false;
    interruptMedia();
    scheduleReconnect();
  };
  Meeting.connect(conn, token);
}

// Part-holders' cameras go up under their own label: the hall puts them in the
// program, so attendees never download them separately (Galene matches a stream's
// label first, then '').
// Each part-holder's camera carries its slot ("participant-1"), so the hall's bridge
// puts it in the scene box made for that slot.
const PARTICIPANT_LABEL = 'participant';
const participantLabel = slot => `${PARTICIPANT_LABEL}-${slot}`;
// 360p like the program's default quality: the hall shows it in a scene box.
const PARTICIPANT_VIDEO = { width: { ideal: 640 }, height: { ideal: 360 }, frameRate: { ideal: 30 } };
const PARTICIPANT_VIDEO_BITRATE = 500000;

function requestMedia() {
  if (!sc) return;
  sc.request({ '': $('audio-only').checked ? ['audio'] : ['audio', 'video'], [PARTICIPANT_LABEL]: [],
              [participantLabel(1)]: [], [participantLabel(2)]: [],
              [participantLabel(3)]: [], [participantLabel(4)]: [] });
}

function scheduleReconnect(now = false) {
  if (finished || !wantGalene || sc || retryTimer) return;
  connectionNote(T.reconnecting);
  const delay = now ? 0 : Math.min(8000, 500 * 2 ** attempt++);
  retryTimer = setTimeout(async () => {
    retryTimer = null;
    try {
      const res = await getToken();
      if (finished || !wantGalene || sc) return;
      const s = res.data.status;
      if (s === 'admitted') return connectGalene(res.data.token);
      if (s === 'ended') return finish(T.ended);
      if (s === 'refused') return finish(T.removed);
      if (s === 'lobby') { wantGalene = false; show('lobby'); return; }
    } catch (e) { /* hall unreachable: try again */ }
    scheduleReconnect();
  }, delay);
}

document.addEventListener('visibilitychange', () => {
  if (document.visibilityState !== 'visible') return;
  if (wakeLock === null && $('wake-lock').checked) requestWakeLock();
  if (wantGalene && !sc) { clearTimeout(retryTimer); retryTimer = null; scheduleReconnect(true); }
});

// ── program playback ──────────────────────────────────────────────────────
// The hall's program is the only stream shown. Every
// other stream is a commenter or a remote part-holder: their voices play here
// directly (the hall feed is mix-minus), and part-holders' video already reaches
// attendees inside the program.
const voices = new Map();

function attachDown(stream, ms) {
  if (Meeting.isProgram(stream)) { attachProgram(ms); return; }
  let a = voices.get(stream.id);
  if (!a) {
    a = document.createElement('audio');
    a.autoplay = true;
    a.hidden = true;
    a.muted = !!speakingGrant && !onStage && !hallEchoCancelled;  // see updateSpeakerSound
    document.body.appendChild(a);
    voices.set(stream.id, a);
  }
  if (a.srcObject !== ms) a.srcObject = ms;
  play(a);
}

function detachDown(stream) {
  const a = voices.get(stream.id);
  if (!a) return;
  voices.delete(stream.id);
  a.srcObject = null;
  a.remove();
}

function play(el) {
  el.play().catch(() => {
    // Autoplay with sound needs a gesture on some browsers.
    $('unmute').hidden = false;
  });
}

function attachProgram(ms) {
  const v = $('program');
  if (v.srcObject !== ms) v.srcObject = ms;
  v.play().then(() => { $('unmute').hidden = true; }).catch(() => { $('unmute').hidden = false; });
  if ('mediaSession' in navigator) {
    navigator.mediaSession.metadata = new MediaMetadata({ title: document.title, artist: 'Solin' });
    navigator.mediaSession.playbackState = 'playing';
  }
}
$('unmute').addEventListener('click', () => {
  updateSpeakerSound();
  $('program').play();
  for (const a of voices.values()) a.play().catch(() => {});
  $('unmute').hidden = true;
});
$('audio-only').addEventListener('change', requestMedia);

// ── hand, microphone, camera ──────────────────────────────────────────────
// A raised hand carries the time it was raised, so the hall can tell a new raise
// from a stale value it already lowered. Lowering always clears it in Galene too.
let handToken = null;
function setHand(raised) {
  handRaised = raised;
  handToken = raised ? Date.now() : null;
  const b = $('hand');
  $('hand-text').textContent = raised ? T.lowerHand : T.raiseHand;
  b.classList.toggle('raised', raised);
  $('fs-hand').classList.toggle('raised', raised);
  $('fs-hand-text').textContent = raised ? T.lowerHand : T.raiseHand;
  label($('fs-hand'), raised ? 'lowerHand' : 'raiseHand');
  if (sc) sc.userAction('setdata', sc.id, { raisehand: handToken });
}
$('hand').addEventListener('click', () => setHand(!handRaised));
$('fs-hand').addEventListener('click', () => setHand(!handRaised));

// A speaker's voice is played in the hall, so the hall's microphones send it back in the
// program, about a second late. Usually the hall removes it (echo cancellation in Solin):
// everyone keeps hearing the meeting while they speak, and the browser's own echo
// cancellation keeps the phone's speaker out of its microphone.
// Without it, a commenter's device mutes the meeting while they speak; part-holders keep
// hearing the hall (they may be in a conversation with someone on the platform), so they
// are asked for headphones.
function updateSpeakerSound() {
  const quiet = !!speakingGrant && !onStage && !hallEchoCancelled;
  $('program').muted = quiet;
  for (const a of voices.values()) a.muted = quiet;
  const note = $('live-note');
  note.textContent = hallEchoCancelled ? '' : (onStage ? T.useHeadphones : T.soundPaused);
  note.hidden = hallEchoCancelled;
}
function setLive(grant) {
  if (grant && speakingGrant && grant !== speakingGrant && !nextSlot) stopMic();
  speakingGrant = grant;
  const value = !!grant;
  // A part-holder's microphone is their own switch: there is nothing to wait for.
  setVoice(nextSlot ? 'open' : 'connecting');
  $('live-banner').hidden = !value;
  updateSpeakerSound();
  $('hand').hidden = value;
  $('fs-hand').hidden = value;
  if (value) exitFullscreen();           // the "you can speak now" banner is below the video
  if (value && present && !nextSlot) startMic();
  else if (!value && !onStage) stopMic();
  expectVoice();
  updatePartControls();
}

// "You can speak now" must wait for the hall: opening the microphone and connecting it take
// a moment, and whatever is said before that is lost.
function setVoice(state) {
  clearTimeout(voiceTimer);
  voiceTimer = null;
  micState = state;
  $('live-banner').classList.toggle('live', state === 'open');
  $('live-text').textContent =
    state === 'open' ? T.youAreLive : state === 'finishing' ? T.finishing : T.connectingMic;
  $('done').disabled = state === 'finishing';
}
function openVoiceIn(ms) {
  clearTimeout(voiceTimer);
  voiceTimer = setTimeout(() => setVoice('open'), ms);
}
function voiceHeard(grant) {
  if (grant && grant === speakingGrant && micState === 'connecting') openVoiceIn(HEARD_MARGIN_MS);
}
function expectVoice() {
  if (speakingGrant && micState === 'connecting' && !voiceTimer && upMic?.pc.connectionState === 'connected') {
    openVoiceIn(HEARD_FALLBACK_MS);
  }
}

// Consent belongs to this page and this assignment only. Never restore it from
// storage or from the hall's camera state (another tab may share this device).
function setAssignment(m) {
  const assigned = !!(m.value && m.slot && m.request);
  if (!assigned && !nextSlot) return;
  if (!assigned || partRequest !== m.request || nextSlot !== m.slot) {
    cameraWanted = stageMicWanted = onStage = false;
    cameraFailure = '';
    stopMic();
    stopCam();
    nextSlot = assigned ? m.slot : 0;
    partRequest = assigned ? m.request : '';
    $('fullscreen').hidden = !canFullscreen && (assigned || !$('program').webkitEnterFullscreen);
    if (assigned && !canFullscreen && $('program').webkitDisplayingFullscreen) {
      $('program').webkitExitFullscreen();
    }
  }
  partSources = assigned ? m.sources : [];
  // The operator may have rejoined while our own media socket stayed open.
  // Its fresh add retires both old publications even for the same source ID.
  if (assigned && (!sourceAuthorized() || m.source === sc?.id)) suspendCapture();
  setOnStage(assigned && !!m.onStage);
  startCam();
}

function setOnStage(value) {
  onStage = value;
  updateSpeakerSound();
  if (!onStage) stopMic();
  else if (stageMicWanted) startMic();
  updatePartControls();
}

function interruptMedia() {
  partSources = [];
  suspendCapture();
  setLive('');
}

function suspendCapture() {
  // An unanswered permission prompt is not consent to retry.
  if (camAttempt) cameraWanted = false;
  stopCam();
  stopMic();
}

function finishTurn() {
  if (!speakingGrant) return;
  pendingDone = speakingGrant;
  sendEvent({ type: 'done', grant: speakingGrant });
  setLive('');
}
$('done').addEventListener('click', () => {
  // Before the hall hears them there is no last word to keep.
  if (nextSlot || micState !== 'open' || !upMic) return finishTurn();
  setVoice('finishing');
  voiceTimer = setTimeout(finishTurn, FINISH_MS);
});
// Timers may stall in the background: never leave a finished microphone open there.
document.addEventListener('visibilitychange', () => {
  if (document.visibilityState === 'hidden' && micState === 'finishing') finishTurn();
});

function setPresent(value) {
  if (present && !value && speakingGrant && !nextSlot) finishTurn();
  if (present && !value) cameraWanted = stageMicWanted = false;
  present = value;
  if (!value) {
    stopMic();
    stopCam();
  } else {
    if (nextSlot ? stageMicWanted : speakingGrant) startMic();
    startCam();
  }
  updatePartControls();
}

function release(stream, publication) {
  if (stream) stream.getTracks().forEach(t => t.stop());
  if (publication) {
    publication.onclose = null;
    try { publication.close(); } catch { /* already closed */ }
  }
}

function sourceAuthorized() {
  return !finished && sc?.socket?.readyState === WebSocket.OPEN &&
    eventsReady && events?.readyState === WebSocket.OPEN && (!nextSlot || partSources.includes(sc.id));
}

function canSpeak() {
  return present && sourceAuthorized() && (!nextSlot || onStage);
}

async function startMic() {
  if (!canSpeak() || upMic || micAttempt) return;
  const attempt = micAttempt = {};
  micFailure = '';
  try {
    const stream = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true }, video: false,
    });
    if (attempt !== micAttempt || !canSpeak()) return release(stream);
    micStream = stream;
    const pub = upMic = sc.newUpStream();
    pub.label = speakingGrant && !nextSlot ? `comment:${speakingGrant}` : 'camera';
    pub.setStream(stream);
    pub.onclose = () => {
      if (upMic !== pub) return;
      if (sourceAuthorized()) stageMicWanted = false;
      upMic = null;
      if (!nextSlot && speakingGrant) finishTurn();
      else stopMic();
    };
    pub.pc.addEventListener('connectionstatechange', () => { if (upMic === pub) expectVoice(); });
    for (const track of stream.getAudioTracks()) {
      track.onended = () => {
        if (upMic !== pub) return;
        stageMicWanted = false;
        if (!nextSlot && speakingGrant) finishTurn();
        else stopMic();
      };
      pub.pc.addTransceiver(track, { direction: 'sendonly', streams: [stream] });
    }
  } catch {
    if (attempt !== micAttempt) return;
    stageMicWanted = false;
    if (!nextSlot && speakingGrant) finishTurn();
    else stopMic();
    micFailure = T.noMic;
  } finally {
    if (attempt === micAttempt) micAttempt = null;
    updatePartControls();
  }
}

function stopMic() {
  if (micAttempt) stageMicWanted = false;
  micAttempt = null;
  micFailure = '';
  release(micStream, upMic);
  micStream = upMic = null;
  updatePartControls();
}

function reportCamera(state, stream = upCam?.id) {
  if (sc && partRequest) {
    sendEvent({ type: 'camera', state, request: partRequest, source: sc.id, stream });
  }
}

function turnCameraOff(state = 'off', stream = upCam?.id) {
  cameraWanted = false;
  cameraFailure = state === 'failed' ? T.noCam : '';
  reportCamera(state, stream);
  stopCam();
}

function canPublishCamera() {
  return cameraWanted && !!nextSlot && present && sourceAuthorized();
}

async function startCam() {
  if (!canPublishCamera() || upCam || camAttempt) return;
  const attempt = camAttempt = {};
  try {
    const stream = await navigator.mediaDevices.getUserMedia({ video: PARTICIPANT_VIDEO, audio: false });
    if (attempt !== camAttempt || !canPublishCamera()) return release(stream);
    camStream = stream;
    const pub = upCam = sc.newUpStream();
    pub.label = participantLabel(nextSlot);
    pub.setStream(stream);
    pub.onclose = () => {
      // Galene closes publications before notifying us of a socket loss.
      if (upCam !== pub || !sourceAuthorized()) return;
      upCam = null;
      turnCameraOff('failed', pub.id);
    };
    const [track] = stream.getVideoTracks();
    if (track.readyState !== 'live') return turnCameraOff('failed');
    track.onended = () => { if (upCam === pub) turnCameraOff('failed'); };
    // Authorization and SDP use different sockets. Wait for the exact stream
    // to be registered before addTransceiver triggers offer negotiation.
    cameraAckTimer = setTimeout(() => turnCameraOff('failed'), 10000);
    reportCamera('ready');
  } catch {
    if (attempt === camAttempt) turnCameraOff('failed');
  } finally {
    if (attempt === camAttempt) camAttempt = null;
    updatePartControls();
  }
}

function acknowledgeCamera(m) {
  if (!cameraAckTimer || !canPublishCamera() || m.request !== partRequest ||
      m.source !== sc.id || m.stream !== upCam.id) return;
  clearTimeout(cameraAckTimer);
  cameraAckTimer = null;
  if (m.state !== 'ready') return turnCameraOff('failed');
  try {
    upCam.pc.addTransceiver(camStream.getVideoTracks()[0], {
      direction: 'sendonly', streams: [camStream], sendEncodings: [{ maxBitrate: PARTICIPANT_VIDEO_BITRATE }],
    });
    updatePartControls();
  } catch {
    turnCameraOff('failed');
  }
}

function stopCam() {
  clearTimeout(cameraAckTimer);
  cameraAckTimer = camAttempt = null;
  release(camStream, upCam);
  camStream = upCam = null;
  updatePartControls();
}

function updatePartControls() {
  const mic = $('part-mic');
  mic.hidden = nextSlot ? !onStage : !canSpeak() || !!speakingGrant;
  mic.disabled = !stageMicWanted && !canSpeak();
  mic.textContent = stageMicWanted || upMic || micAttempt ? T.micOff : T.micOn;
  const controls = nextSlot ? $('part-controls') : $('controls');
  if (mic.parentElement !== controls) controls.append(mic);

  $('part-banner').hidden = !nextSlot;
  $('part-banner').classList.toggle('live', onStage);
  const cam = $('part-cam');
  cam.disabled = !cameraWanted && (!present || !sourceAuthorized());
  cam.classList.toggle('active', cameraWanted);
  $('camera-label').textContent = cameraWanted ? T.cameraOff : T.cameraOn;
  const status = onStage ? T.onAir : upCam && !cameraAckTimer ? T.nextUp : T.preparing;
  const connecting = cameraWanted && (!upCam || cameraAckTimer);
  const note = !sourceAuthorized() ? T.reconnecting : connecting ? T.connecting : cameraFailure;
  $('part-note').textContent = [status, note, micFailure].filter(Boolean).join(' ');
  $('status-line').textContent = nextSlot ? $('part-note').textContent : micFailure || (upMic ? T.micReady : '');

  const selfView = $('self-view');
  if (selfView.srcObject !== camStream) {
    selfView.srcObject = camStream;
    selfView.hidden = !camStream;
    if (camStream) selfView.play().catch(() => {});
  }
}
// The corner takes the camera's own shape, and changes with it when the phone is turned.
function fitSelfView() {
  const v = $('self-view');
  if (!v.videoWidth || !v.videoHeight) return;
  v.style.setProperty('--self-ratio', `${v.videoWidth} / ${v.videoHeight}`);
  v.classList.toggle('portrait', v.videoHeight > v.videoWidth);
}
$('self-view').addEventListener('loadedmetadata', fitSelfView);
$('self-view').addEventListener('resize', fitSelfView);
$('part-mic').addEventListener('click', () => {
  if (stageMicWanted || upMic || micAttempt) {
    stageMicWanted = false;
    stopMic();
  } else if (canSpeak()) {
    stageMicWanted = onStage;
    startMic();
    updatePartControls();
  }
});
$('part-cam').addEventListener('click', () => {
  if (cameraWanted) return turnCameraOff();
  if (!partRequest || !present || !sourceAuthorized()) return;
  cameraWanted = true;
  cameraFailure = '';
  updatePartControls();
  startCam();
});

// ── full screen ───────────────────────────────────────────────────────────
// Keep the part controls in full screen. Native video-only full screen cannot
// include them, so it is available only outside a prepared part.
const stageBox = $('presentation');
const fullscreenElement = () => document.fullscreenElement || document.webkitFullscreenElement || null;
const canFullscreen = !!(stageBox.requestFullscreen || stageBox.webkitRequestFullscreen);
function enterFullscreen() {
  if (!canFullscreen) {
    if (!nextSlot && $('program').webkitEnterFullscreen) $('program').webkitEnterFullscreen();
    return;
  }
  const request = stageBox.requestFullscreen ? stageBox.requestFullscreen() : stageBox.webkitRequestFullscreen();
  Promise.resolve(request).then(() => {
    // Phones turn to landscape where the browser allows it.
    if (screen.orientation && screen.orientation.lock) screen.orientation.lock('landscape').catch(() => {});
  }).catch(() => {});
}
function exitFullscreen() {
  if (!fullscreenElement()) return;
  const exit = document.exitFullscreen || document.webkitExitFullscreen;
  Promise.resolve(exit.call(document)).catch(() => {});
}
function onFullscreenChange() {
  const on = fullscreenElement() === stageBox;
  stageBox.querySelector('.stage').classList.toggle('fullscreen', on);
  label($('fullscreen'), on ? 'exitFullscreen' : 'fullscreen');
}
document.addEventListener('fullscreenchange', onFullscreenChange);
document.addEventListener('webkitfullscreenchange', onFullscreenChange);
$('fullscreen').hidden = !canFullscreen && !$('program').webkitEnterFullscreen;
$('fullscreen').addEventListener('click', () => (fullscreenElement() ? exitFullscreen() : enterFullscreen()));
$('program').addEventListener('dblclick', () => (fullscreenElement() ? exitFullscreen() : enterFullscreen()));

// ── more options (the ⋯ at the bottom) ───────────────────────────────────
function setOptionsOpen(open) {
  $('options').hidden = !open;
  $('more').setAttribute('aria-expanded', String(open));
}
$('more').addEventListener('click', e => { e.stopPropagation(); setOptionsOpen($('options').hidden); });
document.addEventListener('click', e => {
  if (!$('options').hidden && !$('options').contains(e.target)) setOptionsOpen(false);
});
document.addEventListener('keydown', e => { if (e.key === 'Escape') setOptionsOpen(false); });

// ── keep the screen on (optional) ─────────────────────────────────────────
async function requestWakeLock() {
  if (!('wakeLock' in navigator)) return;
  try {
    wakeLock = await navigator.wakeLock.request('screen');
    wakeLock.addEventListener('release', () => { wakeLock = null; });
  } catch (e) { wakeLock = null; }
}
function releaseWakeLock() {
  if (wakeLock) { wakeLock.release(); wakeLock = null; }
}
$('wake-lock').addEventListener('change', e => (e.target.checked ? requestWakeLock() : releaseWakeLock()));

// ── start ─────────────────────────────────────────────────────────────────
(async () => {
  try {
    const info = await (await fetch(`${API}/info`)).json();
    if (info.valid === false) return message(T.invalidLink);
    if (info.title) { $('title').textContent = info.title; document.title = info.title; }
    if (info.ended) return message(T.ended);
    if (info.startsAt) {
      startsAt = Date.parse(info.startsAt);
      clockOffset = info.now ? info.now * 1000 - Date.now() : 0;
      tickCountdown();
    }
  } catch (e) { /* the join request will report problems */ }
  if (me.joined && await resume()) return;
  if (profile.name) $('name').value = profile.name;
  setCount(Number.isInteger(profile.count) && profile.count >= 0 && profile.count <= COUNT_MAX ? profile.count : 1);
  if (linkPassword) { $('password').value = linkPassword; showPasswordField(false); }
  show('name');
  if (!$('name').value) $('name').focus();
  else if (!linkPassword) $('password').focus();
})();
