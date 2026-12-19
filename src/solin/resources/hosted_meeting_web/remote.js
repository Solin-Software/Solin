// Solin hosted meeting — the remote-control page (/<code>/r). Controls Solin from any
// network: the meeting's media and playlists (play, pause, resume, stop), the scenes
// (projection, virtual camera) and recording, and the Timer (start, stop, reset). The
// device is approved once by the operator (see staff.js). Commands are the same objects
// the local-network remote sends; Solin checks each one again.
'use strict';

const STRINGS = {
  en: { camOffNote: 'Turn on the virtual camera to choose its scenes.', video: 'Video', audio: 'Audio', image: 'Image', document: 'Document', browser: 'Web page', announcement: 'Announcement', 
        title: 'Remote control', yourName: 'Your name', password: 'Meeting password', continue: 'Continue',
        approvalHint: 'The meeting operator approves this device the first time.',
        pending: 'Waiting for the operator to approve this device…',
        wrongPassword: 'Wrong password. Check it and try again.',
        tooMany: 'Too many attempts. Wait a few minutes and try again.', needBoth: 'Type your name and the password.',
        media: 'Media', scenes: 'Scenes', timer: 'Timer', play: 'Play', pause: 'Pause', resume: 'Resume', stop: 'Stop',
        playing: 'Playing', paused: 'Paused', loading: 'Loading', playlists: 'Playlists',
        noMedia: 'There is no media for this meeting yet.', preparing: 'Solin is preparing the media list…',
        unavailableItem: 'Unavailable', recording: 'Recording', startRecording: 'Start recording',
        stopRecording: 'Stop recording', virtualCamera: 'Virtual camera',
        on: 'On', off: 'Off', turnOn: 'Turn on', turnOff: 'Turn off',
        noScenes: 'Scenes are not available.',
        vcamStopsRecording: 'Turning off the virtual camera also stops the recording. Turn it off?',
        noTimer: 'The Timer is not available.', start: 'Start', reset: 'Reset', running: 'Running', stopped: 'Stopped',
        next: 'Next', overtime: 'over time', planned: 'Planned {t}',
        lost: 'Reconnecting…', connected: '', ended: 'Remote control is only available while the meeting link is open. The meeting has ended.',
        refused: 'The operator did not approve this device.', removed: 'This device is no longer approved for remote control.',
        changed: 'Solin changed in the meantime. Check and try again.', busy: 'Too many commands. Wait a moment.',
        unavailable: 'Remote control is not available right now.', failed: 'That did not work. Try again.' },
  pt: { camOffNote: 'Ligue a câmera virtual para escolher as cenas.', video: 'Vídeo', audio: 'Áudio', image: 'Imagem', document: 'Documento', browser: 'Página web', announcement: 'Anúncio', 
        title: 'Controle remoto', yourName: 'Seu nome', password: 'Senha da reunião', continue: 'Continuar',
        approvalHint: 'O operador da reunião aprova este aparelho na primeira vez.',
        pending: 'Aguardando o operador aprovar este aparelho…',
        wrongPassword: 'Senha incorreta. Confira e tente de novo.',
        tooMany: 'Tentativas demais. Aguarde alguns minutos e tente de novo.', needBoth: 'Digite seu nome e a senha.',
        media: 'Mídias', scenes: 'Cenas', timer: 'Cronômetro', play: 'Reproduzir', pause: 'Pausar', resume: 'Continuar', stop: 'Parar',
        playing: 'Reproduzindo', paused: 'Pausado', loading: 'Carregando', playlists: 'Listas',
        noMedia: 'Ainda não há mídias para esta reunião.', preparing: 'O Solin está preparando a lista de mídias…',
        unavailableItem: 'Indisponível', recording: 'Gravação', startRecording: 'Iniciar gravação',
        stopRecording: 'Parar gravação', virtualCamera: 'Câmera virtual',
        on: 'Ligada', off: 'Desligada', turnOn: 'Ligar', turnOff: 'Desligar',
        noScenes: 'As cenas não estão disponíveis.',
        vcamStopsRecording: 'Desligar a câmera virtual também para a gravação. Desligar?',
        noTimer: 'O cronômetro não está disponível.', start: 'Iniciar', reset: 'Zerar', running: 'Em andamento', stopped: 'Parado',
        next: 'Próxima', overtime: 'além do tempo', planned: 'Previsto {t}',
        lost: 'Reconectando…', connected: '', ended: 'O controle remoto só funciona enquanto o link da reunião está aberto. A reunião terminou.',
        refused: 'O operador não aprovou este aparelho.', removed: 'Este aparelho não está mais aprovado para o controle remoto.',
        changed: 'O Solin mudou enquanto isso. Confira e tente de novo.', busy: 'Comandos demais. Aguarde um momento.',
        unavailable: 'O controle remoto não está disponível agora.', failed: 'Não funcionou. Tente de novo.' },
  es: { camOffNote: 'Encienda la cámara virtual para elegir sus escenas.', video: 'Video', audio: 'Audio', image: 'Imagen', document: 'Documento', browser: 'Página web', announcement: 'Anuncio', 
        title: 'Control remoto', yourName: 'Su nombre', password: 'Contraseña de la reunión', continue: 'Continuar',
        approvalHint: 'El operador de la reunión aprueba este dispositivo la primera vez.',
        pending: 'Esperando que el operador apruebe este dispositivo…',
        wrongPassword: 'Contraseña incorrecta. Revísela e inténtelo de nuevo.',
        tooMany: 'Demasiados intentos. Espere unos minutos e inténtelo de nuevo.', needBoth: 'Escriba su nombre y la contraseña.',
        media: 'Multimedia', scenes: 'Escenas', timer: 'Cronómetro', play: 'Reproducir', pause: 'Pausar', resume: 'Continuar', stop: 'Detener',
        playing: 'Reproduciendo', paused: 'En pausa', loading: 'Cargando', playlists: 'Listas',
        noMedia: 'Todavía no hay multimedia para esta reunión.', preparing: 'Solin está preparando la lista de multimedia…',
        unavailableItem: 'No disponible', recording: 'Grabación', startRecording: 'Iniciar grabación',
        stopRecording: 'Detener grabación', virtualCamera: 'Cámara virtual',
        on: 'Encendida', off: 'Apagada', turnOn: 'Encender', turnOff: 'Apagar',
        noScenes: 'Las escenas no están disponibles.',
        vcamStopsRecording: 'Apagar la cámara virtual también detiene la grabación. ¿Apagarla?',
        noTimer: 'El cronómetro no está disponible.', start: 'Iniciar', reset: 'Reiniciar', running: 'En curso', stopped: 'Detenido',
        next: 'Siguiente', overtime: 'de tiempo extra', planned: 'Previsto {t}',
        lost: 'Reconectando…', connected: '', ended: 'El control remoto solo funciona mientras el enlace de la reunión está abierto. La reunión ha terminado.',
        refused: 'El operador no aprobó este dispositivo.', removed: 'Este dispositivo ya no está aprobado para el control remoto.',
        changed: 'Solin cambió mientras tanto. Revise e inténtelo de nuevo.', busy: 'Demasiados comandos. Espere un momento.',
        unavailable: 'El control remoto no está disponible ahora.', failed: 'No funcionó. Inténtelo de nuevo.' },
};
const LANG = (navigator.language || 'en').slice(0, 2);
const T = STRINGS[LANG] || STRINGS.en;
const $ = id => document.getElementById(id);
for (const el of document.querySelectorAll('[data-t]')) if (T[el.dataset.t]) el.textContent = T[el.dataset.t];
document.documentElement.lang = STRINGS[LANG] ? LANG : 'en';
document.title = T.title;

const PICTURE_INTERVAL_MS = 60000;
const PLAYING = new Set(['playing', 'paused', 'loading']);
const STALE = new Set(['catalog_stale', 'playback_stale', 'scenes_stale', 'schedule_stale', 'command_id_conflict']);

let remote = null;      // the last view from Solin (media, scenes, timer)
let clockOffset = 0;    // Solin's clock minus this device's clock
let pictures = {};
let lastPictures = 0;
let tab = 'media';
const pending = new Map();

function show(view) {
  for (const v of ['login', 'pending', 'closed', 'console']) $(`view-${v}`).hidden = v !== view;
  if (view !== 'console') $('now-playing').hidden = true;
}
const fill = (text, values) => text.replace(/\{(\w)\}/g, (_, k) => values[k]);
const solinNow = () => Date.now() + clockOffset;

function uuid() {
  if (window.crypto && crypto.randomUUID) return crypto.randomUUID();
  const b = new Uint8Array(16);
  crypto.getRandomValues(b);
  b[6] = (b[6] & 0x0f) | 0x40; b[8] = (b[8] & 0x3f) | 0x80;
  const h = Array.from(b, x => x.toString(16).padStart(2, '0')).join('');
  return `${h.slice(0, 8)}-${h.slice(8, 12)}-${h.slice(12, 16)}-${h.slice(16, 20)}-${h.slice(20)}`;
}

function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined && text !== null) e.textContent = text;
  return e;
}
function button(label, onClick, cls = '', disabled = false) {
  const b = el('button', cls, label);
  b.disabled = disabled;
  b.addEventListener('click', onClick);
  return b;
}

// Play, pause and stop are icons; the label is read out by screen readers and shown on hover.
const ICONS = { play: 'M8 5.5v13l10.5-6.5z', pause: 'M6.5 5h4v14h-4zM13.5 5h4v14h-4z', stop: 'M6 6h12v12H6z' };
function setIcon(b, name, label) {
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  svg.setAttribute('viewBox', '0 0 24 24');
  svg.setAttribute('aria-hidden', 'true');
  const path = document.createElementNS('http://www.w3.org/2000/svg', 'path');
  path.setAttribute('d', ICONS[name]);
  svg.append(path);
  b.replaceChildren(svg);
  b.classList.add('icon-button');
  b.setAttribute('aria-label', label);
  b.title = label;
  return b;
}

function clock(seconds) {
  const s = Math.max(0, Math.floor(seconds));
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), r = s % 60;
  return h ? `${h}:${String(m).padStart(2, '0')}:${String(r).padStart(2, '0')}` : `${m}:${String(r).padStart(2, '0')}`;
}

// ── commands ───────────────────────────────────────────────────────────────
let notice = 0;
function say(text) {
  $('notice').textContent = text;
  $('notice').hidden = !text;
  clearTimeout(notice);
  if (text) notice = setTimeout(() => { $('notice').hidden = true; }, 6000);
}
function send(family, payload) {
  const id = uuid();
  pending.set(id, setTimeout(() => { pending.delete(id); }, 15000));
  session.send({ type: 'remote', id, family, payload: { commandId: uuid(), ...payload } });
}
function onResult(m) {
  clearTimeout(pending.get(m.id));
  pending.delete(m.id);
  if (m.ok) { say(''); return; }
  const code = (m.error && m.error.code) || 'failed';
  if (STALE.has(code)) say(T.changed);
  else if (code === 'busy') say(T.busy);
  else if (code === 'unavailable') say(T.unavailable);
  else say((m.error && m.error.message) || T.failed);
}

// ── media ──────────────────────────────────────────────────────────────────
// A small thumbnail of each video and image, for reference. The page keeps the ones it got
// (here and in localStorage, by thumbnail id, which changes when the media does) and asks
// Solin only for the missing ones, a few at a time.
const THUMB_KINDS = new Set(['video', 'image']);
const THUMB_BATCH = 12;
const THUMB_PREFIX = 'solin-remote-thumb:';
const thumbs = new Map();
const thumbWanted = new Map();   // thumbnail id → {collectionId, nodeId, thumbnailId}
const thumbAsked = new Set();
let thumbInFlight = 0;   // when the pending request was sent (0: none)

function storedThumb(id) {
  if (thumbs.has(id)) return thumbs.get(id);
  try {
    const url = localStorage.getItem(THUMB_PREFIX + id);
    if (url) thumbs.set(id, url);
    return url;
  } catch (e) { return null; }
}
function keepThumb(id, url) {
  thumbs.set(id, url);
  try { localStorage.setItem(THUMB_PREFIX + id, url); } catch (e) { /* storage full: memory only */ }
}
function pruneThumbs(current) {
  try {
    for (let i = localStorage.length - 1; i >= 0; i--) {
      const key = localStorage.key(i);
      if (key && key.startsWith(THUMB_PREFIX) && !current.has(key.slice(THUMB_PREFIX.length))) localStorage.removeItem(key);
    }
  } catch (e) { /* no storage */ }
}
function askThumbs() {
  // An answer lost to a reconnection does not block the next request for long.
  if (thumbInFlight && Date.now() - thumbInFlight < 15000) return;
  const items = [];
  for (const [id, item] of thumbWanted) {
    if (thumbs.has(id) || thumbAsked.has(id)) continue;
    items.push(item);
    thumbAsked.add(id);
    if (items.length === THUMB_BATCH) break;
  }
  if (!items.length) return;
  thumbInFlight = Date.now();
  session.send({ type: 'thumbnails', items });
}
function onThumbs(m) {
  thumbInFlight = 0;
  if (m.busy) {   // asked too often: try the same ones again a little later
    thumbAsked.clear();
    setTimeout(askThumbs, 5000);
    return;
  }
  for (const [id, url] of Object.entries(m.thumbnails || {})) {
    if (typeof url !== 'string' || !url.startsWith('data:image/jpeg;base64,')) continue;
    keepThumb(id, url);
    for (const img of document.querySelectorAll('img[data-thumb]')) if (img.dataset.thumb === id) img.src = url;
  }
  askThumbs();
}
function thumbFor(collection, node) {
  const id = node.thumbnailId;
  if (!id || !THUMB_KINDS.has(node.mediaKind)) return null;
  const box = el('span', 'thumb');
  const img = el('img');
  img.alt = '';
  img.dataset.thumb = id;
  const url = storedThumb(id);
  if (url) img.src = url;
  else thumbWanted.set(id, { collectionId: collection.id, nodeId: node.id, thumbnailId: id });
  box.append(img);
  return box;
}

function isCurrent(playback, collectionId, nodeId) {
  const o = playback && playback.origin;
  return !!o && PLAYING.has(playback.state) && o.collectionId === collectionId && o.nodeId === nodeId;
}

function mediaItem(collection, node, media) {
  const li = el('li', 'media-item');
  if (isCurrent(media.playback, collection.id, node.id)) li.classList.add('current');
  const thumb = thumbFor(collection, node);
  if (thumb) li.append(thumb);
  const text = el('span', 'item-text');
  text.append(el('span', 'item-title', node.title));
  const meta = [T[node.mediaKind] || '', node.durationMs ? clock(node.durationMs / 1000) : ''].filter(Boolean).join(' · ');
  if (!node.available) text.append(el('span', 'muted', T.unavailableItem));
  else if (meta) text.append(el('span', 'muted', meta));
  li.append(text);
  const source = collection.kind === 'playlist' ? 'playlist' : 'meeting';
  li.append(setIcon(button('', () => send('media', {
    type: 'play', origin: { source, collectionId: collection.id, nodeId: node.id },
    catalogRevision: media.catalogRevision, startPaused: false,
  }), 'primary', !node.available), 'play', `${T.play}: ${node.title}`));
  return li;
}

function nodes(collection, list, media) {
  const ul = el('ul', 'media-list');
  for (const node of list || []) {
    if (node.kind === 'media') { ul.append(mediaItem(collection, node, media)); continue; }
    const li = el('li', `media-group ${node.kind}`);
    if (node.color) li.style.setProperty('--section', node.color);
    li.append(el(node.kind === 'marker' ? 'p' : 'h3', node.kind === 'marker' ? 'marker' : '', node.title));
    if (node.children && node.children.length) li.append(nodes(collection, node.children, media));
    ul.append(li);
  }
  return ul;
}

function renderMedia(media) {
  const box = $('collections');
  const empty = $('media-empty');
  if (!media || !media.ready) {
    box.replaceChildren();
    empty.textContent = media ? T.preparing : T.unavailable;
    empty.hidden = false;
    renderNowPlaying(null);
    return;
  }
  thumbWanted.clear();
  const meetings = media.collections.filter(c => c.kind === 'meeting');
  const lists = media.collections.filter(c => c.kind === 'playlist');
  const parts = [];
  for (const c of meetings) {
    const card = el('section', 'collection');
    card.append(el('h2', '', c.title));
    if (c.subtitle) card.append(el('p', 'muted', c.subtitle));
    card.append(nodes(c, c.nodes, media));
    parts.push(card);
  }
  if (lists.length) {
    parts.push(el('h2', 'group-title', T.playlists));
    for (const c of lists) {
      const card = el('details', 'collection playlist');
      card.open = lists.length === 1 || c.nodes.some(n => isCurrent(media.playback, c.id, n.id));
      const summary = el('summary', '', c.title);
      card.append(summary, nodes(c, c.nodes, media));
      parts.push(card);
    }
  }
  box.replaceChildren(...parts);
  const current = new Set(Array.from(document.querySelectorAll('img[data-thumb]'), img => img.dataset.thumb));
  pruneThumbs(current);
  askThumbs();
  empty.textContent = T.noMedia;
  empty.hidden = media.collections.some(c => c.nodes.length);
  renderNowPlaying(media.playback);
}

function renderNowPlaying(playback) {
  const bar = $('now-playing');
  const active = playback && PLAYING.has(playback.state);
  bar.hidden = !active || $('view-console').hidden;
  document.body.classList.toggle('with-player', !bar.hidden);
  if (!active) return;
  $('np-state').textContent = T[playback.state] || '';
  $('np-title').textContent = playback.title || '';
  const toggle = $('np-toggle');
  const paused = playback.state === 'paused';
  setIcon(toggle, paused ? 'play' : 'pause', paused ? T.resume : T.pause);
  toggle.disabled = paused ? !playback.canResume : !playback.canPause;
  toggle.onclick = () => send('media', { type: paused ? 'resume' : 'pause', playbackSessionId: playback.sessionId });
  setIcon($('np-stop'), 'stop', T.stop);
  $('np-stop').disabled = !playback.canStop;
  $('np-stop').onclick = () => send('media', { type: 'stop' });
}

// ── scenes and recording ───────────────────────────────────────────────────
function sceneCommand(scenes, payload) {
  send('scenes', { contextId: scenes.contextId, revision: scenes.revision, ...payload });
}

let cameraWasOn = false;
function renderScenes(scenes) {
  const list = $('scenes');
  const empty = $('scenes-empty');
  const tools = $('scene-tools');
  if (!scenes || !scenes.scenes || !scenes.scenes.length) {
    list.replaceChildren();
    tools.hidden = true;
    $('scenes-off').hidden = true;
    empty.textContent = T.noScenes;
    empty.hidden = false;
    return;
  }
  empty.hidden = true;
  tools.hidden = false;
  const vcam = scenes.outputs.virtualCamera;
  const rec = scenes.recording;
  const recording = rec.status === 'recording';
  $('rec-toggle').hidden = !rec.supported;
  $('rec-toggle').textContent = recording ? T.stopRecording : T.startRecording;
  $('rec-toggle').className = recording ? 'danger' : 'outline';
  $('rec-toggle').disabled = recording ? !rec.canStop : !rec.canStart;
  $('rec-toggle').onclick = () => sceneCommand(scenes, { type: recording ? 'stop_recording' : 'start_recording' });
  $('rec-dot').classList.toggle('on', recording);
  $('vcam-state').textContent = vcam.enabled ? T.on : T.off;
  $('vcam-state').className = vcam.enabled ? 'badge state-on' : 'badge';
  // The scenes are the virtual camera's: with it off there is nothing to choose.
  list.hidden = !vcam.enabled;
  $('scenes-off').textContent = T.camOffNote;
  $('scenes-off').hidden = vcam.enabled;
  if (vcam.enabled && !cameraWasOn) askPictures(true);
  cameraWasOn = vcam.enabled;
  $('vcam-toggle').textContent = vcam.enabled ? T.turnOff : T.turnOn;
  $('vcam-toggle').disabled = !vcam.canToggle;
  $('vcam-toggle').onclick = () => {
    const confirmStop = vcam.enabled && recording;
    if (confirmStop && !window.confirm(T.vcamStopsRecording)) return;
    sceneCommand(scenes, { type: 'set_virtual_camera', enabled: !vcam.enabled, confirmStop });
  };
  tick();
  // As in Solin's scenes strip: a tap on a card puts that scene on the virtual camera, and
  // the chosen card is outlined. It follows the scene Solin was asked for (desired), so the
  // tap answers at once.
  const chosen = vcam.desiredSceneId || vcam.appliedSceneId;
  list.replaceChildren(...scenes.scenes.map(scene => {
    const li = el('li', 'scene');
    const selected = scene.id === chosen;
    const card = button('', () => {
      if (!selected) sceneCommand(scenes, { type: 'select_scene', sceneId: scene.id, output: 'virtual_camera' });
    }, `scene-card${selected ? ' selected' : ''}`, !vcam.canSelect);
    card.setAttribute('aria-pressed', String(selected));
    const picture = el('div', 'scene-picture');
    if (pictures[scene.id]) {
      const img = el('img');
      img.src = pictures[scene.id];
      img.alt = '';
      picture.append(img);
    }
    card.append(picture, el('span', 'scene-name', scene.name));
    li.append(card);
    return li;
  }));
}

function askPictures(force = false) {
  if (document.visibilityState !== 'visible' || $('view-console').hidden) return;
  const scenes = remote && remote.scenes;
  if (!scenes || !scenes.outputs || !scenes.outputs.virtualCamera.enabled) return;   // scenes hidden
  if (!force && Date.now() - lastPictures < PICTURE_INTERVAL_MS) return;
  lastPictures = Date.now();
  session.send({ type: 'pictures' });
}

// ── Timer ──────────────────────────────────────────────────────────────────
function elapsed(live) {
  if (!live) return 0;
  const running = live.state === 'running' ? Math.max(0, solinNow() - live.epochMs) / 1000 : 0;
  return live.elapsedSeconds + running;
}

function renderTimer(timer) {
  const empty = $('timer-empty');
  const partsList = $('parts');
  if (!timer) {
    partsList.replaceChildren();
    $('timer-live').hidden = true;
    empty.textContent = T.noTimer;
    empty.hidden = false;
    return;
  }
  empty.hidden = true;
  const live = timer.live;
  $('timer-live').hidden = !live.active;
  $('timer-part').textContent = live.title || '';
  $('timer-planned').textContent = live.plannedSeconds ? fill(T.planned, { t: clock(live.plannedSeconds) }) : '';
  $('timer-stop').disabled = live.state !== 'running';
  $('timer-stop').onclick = () => send('timer', { type: 'stop_part', partId: live.partId });
  const nextId = (timer.parts.find(p => p.state === 'idle' && p.id !== live.partId) || {}).id;
  let lastSection = '';
  partsList.replaceChildren(...timer.parts.map(part => {
    const li = el('li', 'part');
    const running = live.active && live.partId === part.id && live.state === 'running';
    li.classList.toggle('running', running);
    li.classList.toggle('next', part.id === nextId && !running);
    li.classList.toggle('done', part.state === 'stopped');
    if (part.section && part.section !== lastSection) li.append(el('p', 'part-section', part.section));
    if (part.section) lastSection = part.section;
    const row = el('div', 'part-row');
    const text = el('span', 'item-text');
    text.append(el('span', 'item-title', `${part.number ? `${part.number}. ` : ''}${part.title}`));
    const status = running ? T.running : part.state === 'stopped' ? T.stopped : part.id === nextId ? T.next : '';
    text.append(el('span', 'muted', [part.plannedLabel, status].filter(Boolean).join(' · ')));
    row.append(text);
    if (part.state === 'stopped' && !running) {
      row.append(button(T.reset, () => send('timer', { type: 'reset_part', scheduleRevision: timer.scheduleRevision, partId: part.id })));
    }
    if (!running) {
      row.append(button(T.start, () => send('timer', { type: 'start_part', scheduleRevision: timer.scheduleRevision, partId: part.id }),
                        part.id === nextId ? 'primary' : ''));
    }
    li.append(row);
    return li;
  }));
  tick();
}

function tick() {
  if (!remote) return;
  const timer = remote.timer;
  if (timer && timer.live.active) {
    const live = timer.live;
    const spent = elapsed(live);
    const over = live.direction === 'down' && live.plannedSeconds && spent > live.plannedSeconds;
    const shown = live.direction === 'down' ? Math.abs(live.plannedSeconds - spent) : spent;
    $('timer-clock').textContent = `${over ? '+' : ''}${clock(shown)}`;
    $('timer-clock').classList.toggle('over', !!over);
  }
  const rec = remote.scenes && remote.scenes.recording;
  if (rec && rec.status === 'recording' && rec.startedAtEpochMs) {
    $('rec-time').textContent = clock((solinNow() - rec.startedAtEpochMs) / 1000);
  } else {
    $('rec-time').textContent = '';
  }
}
setInterval(tick, 250);

// ── tabs ───────────────────────────────────────────────────────────────────
function selectTab(name) {
  tab = name;
  for (const t of ['media', 'scenes', 'timer']) {
    $(`tab-${t}`).setAttribute('aria-selected', String(t === name));
    $(`panel-${t}`).hidden = t !== name;
  }
  if (name === 'scenes') askPictures();
}
for (const t of ['media', 'scenes', 'timer']) $(`tab-${t}`).addEventListener('click', () => selectTab(t));
selectTab('media');

function render(m) {
  if (m.ended) {
    show('closed');
    $('closed-text').textContent = T.ended;
    return;
  }
  remote = m.remote || { media: null, scenes: null, timer: null };
  if (typeof m.now === 'number') clockOffset = m.now - Date.now();
  renderMedia(remote.media);
  renderScenes(remote.scenes);
  renderTimer(remote.timer);
}

document.addEventListener('visibilitychange', () => askPictures());
setInterval(() => askPictures(), 5000);

// ── session ────────────────────────────────────────────────────────────────
const session = StaffSession.start('remote', {
  login(reason) {
    show('login');
    $('state').textContent = '';
    const error = $('form-error');
    error.hidden = !reason;
    error.textContent = reason === 'password' ? T.wrongPassword : reason === 'too many attempts' ? T.tooMany : reason ? T.failed : '';
  },
  pending() { show('pending'); $('state').textContent = ''; },
  ready() {
    show('console');
    $('state').textContent = T.connected;
    thumbInFlight = 0;
    thumbAsked.clear();
    askPictures(true);
  },
  view(m) {
    if ($('view-console').hidden && !m.ended) show('console');
    $('state').textContent = T.connected;
    render(m);
  },
  message(type, m) {
    if (type === 'result') { onResult(m); return; }
    if (type === 'thumbnails') { onThumbs(m); return; }
    if (type === 'pictures') {
      pictures = m.pictures || {};
      if (remote) renderScenes(remote.scenes);
      return;
    }
    if (type === 'login') {
      $('form-error').hidden = false;
      $('form-error').textContent = m.reason === 'too many attempts' ? T.tooMany : T.failed;
      return;
    }
    if (type === 'refused' || type === 'removed' || type === 'ended') {
      show('closed');
      $('closed-text').textContent = T[type];
      $('state').textContent = '';
    }
  },
  offline() { $('state').textContent = T.lost; },
});

$('login-form').addEventListener('submit', event => {
  event.preventDefault();
  const name = $('name').value.trim(), password = $('password').value.trim();
  if (!name || !password) {
    $('form-error').hidden = false;
    $('form-error').textContent = T.needBoth;
    return;
  }
  $('form-error').hidden = true;
  session.login(name, password);
});
