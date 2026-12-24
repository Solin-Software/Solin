// Solin hosted meeting — the remote moderator's page. The same power as the Solin
// operator over people: the lobby, calling on and releasing commenters, the
// microphones, raised hands and removing someone. Not the program, the links or the
// end of the meeting. The device is approved once by the operator (see staff.js).
'use strict';

const STRINGS = {
  en: { title: 'Moderator', yourName: 'Your name', password: 'Meeting password', continue: 'Continue',
        approvalHint: 'The meeting operator approves this device the first time.',
        pending: 'Waiting for the operator to approve this device…', lobby: 'Lobby', hands: 'Raised hands', commenting: 'Commenting', lowerAll: 'Lower all', more: 'More', part: 'Part',
        partHolder: 'Part-holder', notPartHolder: 'Not a part-holder', next: 'Next participant (camera on)', notNext: 'Not next', nextTag: 'Next', onAir: 'On air', endPart: 'End part', showPart: 'Show part',
        attendees: 'Attendees', admit: 'Admit', refuse: 'Refuse', callOn: 'Call on',
        done: 'Done', lower: 'Lower', remove: 'Remove', lockMics: 'Lock microphones', unlockMics: 'Unlock microphones',
        officialTitle: 'Attendance count', officialDetail: 'people on {d} devices', copy: 'Copy', copied: 'Copied',
        ok: 'OK', lost: 'Reconnecting…', ended: 'The meeting has ended.',
        refused: 'The operator did not approve this device.', removed: 'This device is no longer approved.',
        wrongPassword: 'Wrong password. Check it and try again.',
        tooMany: 'Too many attempts. Wait a few minutes and try again.', needBoth: 'Type your name and the password.',
        stage: 'Stage', moderator: 'Moderator', remote: 'Remote control', confirmRemove: 'Remove {n} from the meeting?', options: 'More options', watching: '{p} people watching', watchingOne: '1 person watching', lobbySound: 'Beep on arrivals and raised hands', startsIn: 'The meeting starts in' },
  pt: { title: 'Moderador', yourName: 'Seu nome', password: 'Senha da reunião', continue: 'Continuar',
        approvalHint: 'O operador da reunião aprova este aparelho na primeira vez.',
        pending: 'Aguardando o operador aprovar este aparelho…', lobby: 'Sala de espera', hands: 'Mãos levantadas', commenting: 'Comentando', lowerAll: 'Abaixar todas', more: 'Mais', part: 'Parte',
        partHolder: 'Tem parte', notPartHolder: 'Não tem parte', next: 'Próximo participante (câmera ligada)', notNext: 'Não é o próximo', nextTag: 'Próximo', onAir: 'No ar', endPart: 'Encerrar parte', showPart: 'Mostrar parte',
        attendees: 'Assistência', admit: 'Admitir', refuse: 'Recusar', callOn: 'Dar a palavra',
        done: 'Encerrar', lower: 'Abaixar', remove: 'Remover', lockMics: 'Bloquear microfones', unlockMics: 'Liberar microfones',
        officialTitle: 'Contagem da assistência', officialDetail: 'pessoas em {d} aparelhos', copy: 'Copiar', copied: 'Copiado',
        ok: 'OK', lost: 'Reconectando…', ended: 'A reunião terminou.',
        refused: 'O operador não aprovou este aparelho.', removed: 'Este aparelho não está mais aprovado.',
        wrongPassword: 'Senha incorreta. Confira e tente de novo.',
        tooMany: 'Tentativas demais. Aguarde alguns minutos e tente de novo.', needBoth: 'Digite seu nome e a senha.',
        stage: 'Tribuna', moderator: 'Moderador', remote: 'Controle remoto', confirmRemove: 'Remover {n} da reunião?', options: 'Mais opções', watching: '{p} pessoas assistindo', watchingOne: '1 pessoa assistindo', lobbySound: 'Bipe ao chegar e ao levantar a mão', startsIn: 'A reunião começa em' },
  es: { title: 'Moderador', yourName: 'Su nombre', password: 'Contraseña de la reunión', continue: 'Continuar',
        approvalHint: 'El operador de la reunión aprueba este dispositivo la primera vez.',
        pending: 'Esperando que el operador apruebe este dispositivo…', lobby: 'Sala de espera', hands: 'Manos levantadas', commenting: 'Comentando', lowerAll: 'Bajar todas', more: 'Más', part: 'Asignación',
        partHolder: 'Tiene asignación', notPartHolder: 'Sin asignación', next: 'Siguiente participante (cámara encendida)', notNext: 'No es el siguiente', nextTag: 'Siguiente', onAir: 'Al aire', endPart: 'Terminar asignación', showPart: 'Mostrar asignación',
        attendees: 'Asistentes', admit: 'Admitir', refuse: 'Rechazar', callOn: 'Dar la palabra',
        done: 'Terminar', lower: 'Bajar', remove: 'Retirar', lockMics: 'Bloquear micrófonos', unlockMics: 'Desbloquear micrófonos',
        officialTitle: 'Conteo de asistencia', officialDetail: 'personas en {d} dispositivos', copy: 'Copiar', copied: 'Copiado',
        ok: 'OK', lost: 'Reconectando…', ended: 'La reunión ha terminado.',
        refused: 'El operador no aprobó este dispositivo.', removed: 'Este dispositivo ya no está aprobado.',
        wrongPassword: 'Contraseña incorrecta. Revísela e inténtelo de nuevo.',
        tooMany: 'Demasiados intentos. Espere unos minutos e inténtelo de nuevo.', needBoth: 'Escriba su nombre y la contraseña.',
        stage: 'Plataforma', moderator: 'Moderador', remote: 'Control remoto', confirmRemove: '¿Retirar a {n} de la reunión?', options: 'Más opciones', watching: '{p} personas viendo', watchingOne: '1 persona viendo', lobbySound: 'Pitido al llegar y al levantar la mano', startsIn: 'La reunión empieza en' },
};
const LANG = (navigator.language || 'en').slice(0, 2);
const T = STRINGS[LANG] || STRINGS.en;
const $ = id => document.getElementById(id);
for (const el of document.querySelectorAll('[data-t]')) if (T[el.dataset.t]) el.textContent = T[el.dataset.t];
document.documentElement.lang = STRINGS[LANG] ? LANG : 'en';
document.title = T.title;

function show(view) {
  for (const v of ['login', 'pending', 'console']) $(`view-${v}`).hidden = v !== view;
}
const fill = (text, values) => text.replace(/\{(\w)\}/g, (_, k) => values[k]);

function button(label, onClick, cls = '') {
  const b = document.createElement('button');
  b.textContent = label;
  if (cls) b.className = cls;
  b.addEventListener('click', onClick);
  return b;
}
// Less frequent actions (part-holder, remove) are in a ⋯ menu on each line.
const DOTS = '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="5" cy="12" r="1.6"/><circle cx="12" cy="12" r="1.6"/><circle cx="19" cy="12" r="1.6"/></svg>';
const HAND = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M23 5.5V20c0 2.2-1.8 4-4 4h-7.3c-1.08 0-2.1-.43-2.85-1.19L1 14.83s1.26-1.23 1.3-1.25c.22-.19.49-.29.79-.29.22 0 .42.06.6.16.04.01 4.31 2.46 4.31 2.46V4c0-.83.67-1.5 1.5-1.5S11 3.17 11 4v7h1V1.5c0-.83.67-1.5 1.5-1.5S15 .67 15 1.5V11h1V2.5c0-.83.67-1.5 1.5-1.5s1.5.67 1.5 1.5V11h1V5.5c0-.83.67-1.5 1.5-1.5s1.5.67 1.5 1.5z"/></svg>';
const MIC = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3a3 3 0 0 0-3 3v6a3 3 0 0 0 6 0V6a3 3 0 0 0-3-3zM5 11a7 7 0 0 0 14 0M12 18v3"/></svg>';
function iconButton(svg, label, onClick, cls = '') {
  const b = document.createElement('button');
  b.className = `icon-btn ${cls}`.trim();
  b.innerHTML = svg;
  b.title = label;
  b.setAttribute('aria-label', label);
  b.addEventListener('click', onClick);
  return b;
}
function group(...buttons) {
  const span = document.createElement('span');
  span.className = 'btn-group';
  span.append(...buttons);
  return span;
}
// Badges use role-* classes: `stage` is already the video box's class.
function row(name, extra, buttons, role, tag = '') {
  const li = document.createElement('li');
  const label = document.createElement('span');
  label.className = 'name';
  label.textContent = name;

  li.append(label);
  // The part-holder tag sits on the right, before the buttons (a gap after the name).
  if (tag) { const t = document.createElement('span'); t.className = 'badge role-part'; t.textContent = tag; li.append(t); }
  li.append(...buttons);
  // How many watch on the device, at the end of the line.
  // Empty for "already counted" (counted on another device); the column keeps its width.
  if (extra !== null) {
    const small = document.createElement('span');
    small.className = 'muted count';
    small.textContent = extra;
    li.append(small);
  }
  if (role) { const b = document.createElement('span'); b.className = `badge role-${role}`; b.textContent = T[role] || role; li.append(b); }
  return li;
}
const countLabel = a => (a.count === 0 ? '' : String(a.count));

let seenCount = '';
let beforeMeeting = false, lastView = null;  // re-drawn when the meeting starts
const session = StaffSession.start('moderator', {
  login(reason) {
    show('login');
    $('form-error').hidden = !reason;
    $('form-error').textContent = reason === 'password' ? T.wrongPassword : reason ? T.tooMany : '';
  },
  pending() { $('state').textContent = ''; show('pending'); },
  ready() { $('state').textContent = ''; show('console'); },
  view(m) { lastView = m; render(m); },
  message(type, m) {
    if (type === 'official_count') { showOfficial(m); return; }
    show(null);
    $('state').textContent = T[type] || '';
  },
  offline() { $('state').textContent = T.lost; },
});

function render(m) {
  show('console');
  $('state').textContent = m.ended ? T.ended : '';
  $('mics').textContent = m.micsLocked === false ? T.lockMics : T.unlockMics;
  $('mics').onclick = () => { session.command('lock_mics', m.micsLocked === false); setOptionsOpen(false); };
  announce(m.lobby, m.hands);
  $('watching').textContent = m.people === 1 ? T.watchingOne : fill(T.watching, { p: m.people || 0 });
  // Empty: no space before the meeting; during it, the panel slides away (see app.css).
  $('lobby-panel').classList.toggle('empty', m.lobby.length === 0);
  $('lobby').replaceChildren(...m.lobby.map(a => row(a.name, countLabel(a), [group(
    button(T.admit, () => session.command('admit', a.device), 'primary'),
    button(T.refuse, () => session.command('remove', a.device), 'refuse'),
  )])));
  $('staff').replaceChildren(...(m.staff || []).map(s => row(s.name, null, [], s.role)));
  // During the meeting, raised hands get their own card on top, in the order raised,
  // and whoever has the floor stays in it too; before it, hands lead the list instead.
  // People who are offline go last, before the stage and moderator devices.
  const handOrder = m.hands.map(a => a.device);
  const speakers = m.attendees.filter(a => a.live);   // several may comment at once
  const nextUp = m.next || [];   // next participants: camera open, on air while their scene is shown
  const handsCard = nextUp.length > 0 || (!beforeMeeting && (handOrder.length > 0 || speakers.length > 0));
  $('hands-panel').classList.toggle('empty', !handsCard);
  // "Commenting" only while someone has the floor; otherwise it holds raised hands
  $('hands-title').textContent = speakers.length ? T.commenting : nextUp.length ? T.part : T.hands;
  $('hands').replaceChildren(...(handsCard ? [
    ...nextUp.map(nextRow),
    ...speakers.map(speakerRow),
    ...m.hands.filter(a => !a.live).map(a => row(a.name, countLabel(a), [  // the speaker is listed once
      iconButton(MIC, T.callOn, () => session.command('call_on', a.device), 'mic filled'),
      iconButton(HAND, T.lower, () => session.command('lower_hand', a.device), 'lower'),
    ])),
  ] : []));
  $('lower-all').hidden = m.hands.length < 2;
  // Show part until the part is on air; End part throughout.
  $('part-actions').hidden = nextUp.length === 0;
  $('show-part').hidden = nextUp.some(a => a.onStage);
  const rank = a => (beforeMeeting && handOrder.includes(a.device) ? handOrder.indexOf(a.device) : handOrder.length);
  // with the card, the people in it are listed only there
  const inCard = a => handsCard && (handOrder.includes(a.device) || a.live || !!a.nextSlot);
  const attendees = m.attendees.filter(a => !inCard(a))
    .sort((p, q) => (!p.connected - !q.connected) || rank(p) - rank(q));
  $('attendees').replaceChildren(...attendees.map(a => {
    const raised = handOrder.includes(a.device);
    const li = row(a.name + (raised ? '\u00a0✋' : ''), countLabel(a), [
      ...(raised && beforeMeeting ? [button(T.lower, () => session.command('lower_hand', a.device), 'primary')] : []),
      ...(a.live ? [button(T.done, () => session.command('done', a.device), 'danger')]
        // offline: nothing to call on, and no menu, while away
        : !a.connected ? []
        : [iconButton(MIC, T.callOn, () => session.command('call_on', a.device), 'mic')]),
      ...(a.connected ? [iconButton(DOTS, T.more, e => openRowMenu(e.currentTarget, a), 'row-more')] : []),
    ], undefined, partTag(a));
    li.classList.toggle('offline', !a.connected);
    li.classList.toggle('live', !!a.live);
    li.classList.toggle('raised', raised);
    return li;
  }));
  if (m.officialCount) showOfficial(m.officialCount);
}

// Whoever has the floor, at the top of the card: their name and Done.
function speakerRow(a) {
  const li = row(a.name, countLabel(a), [button(T.done, () => session.command('done', a.device), 'danger')],
                 undefined, partTag(a));
  li.classList.add('live');
  return li;
}

// Part-holders (any number) are prepared; up to two of them are the next participants.
const partTag = a => (a.partHolder ? T.part : '');

// A next participant, in the card: "Next" (camera open), then "On air" with their scene.
function nextRow(a) {
  const li = row(a.name, countLabel(a), [iconButton(DOTS, T.more, e => openRowMenu(e.currentTarget, a), 'row-more')],
                 undefined, a.onStage ? T.onAir : T.nextTag);
  li.classList.toggle('live', !!a.onStage);
  return li;
}

// The ⋯ menu of a line: part-holder on or off (two at most, one per video slot), and remove.
function openRowMenu(anchor, a) {
  const menu = $('row-menu');
  const item = (label, onClick, cls = '') => button(label, () => { closeRowMenu(); onClick(); }, cls);
  const nextFull = ((lastView && lastView.next) || []).length >= 2;
  menu.replaceChildren(
    item(a.partHolder ? T.notPartHolder : T.partHolder, () => session.command('set_part_holder', a.device, !a.partHolder)),
    ...(a.nextSlot ? [item(T.notNext, () => session.command('set_next', a.device, false))]
      : a.partHolder && !nextFull ? [item(T.next, () => session.command('set_next', a.device, true))] : []),
    item(T.remove, () => { if (confirm(fill(T.confirmRemove, { n: a.name }))) session.command('remove', a.device); }, 'danger-text'),
  );
  menu.hidden = false;
  const r = anchor.getBoundingClientRect();
  menu.style.top = `${window.scrollY + r.bottom + 4}px`;
  menu.style.left = `${Math.max(8, window.scrollX + r.right - menu.offsetWidth)}px`;
}
function closeRowMenu() { $('row-menu').hidden = true; }
document.addEventListener('click', e => {
  if (!$('row-menu').hidden && !$('row-menu').contains(e.target) && !e.target.closest('.row-more')) closeRowMenu();
});
document.addEventListener('keydown', e => { if (e.key === 'Escape') closeRowMenu(); });

// The clipboard API needs HTTPS; on the hall's plain-HTTP address, the old way.
function copyText(text) {
  if (navigator.clipboard && window.isSecureContext) { navigator.clipboard.writeText(text).catch(() => {}); return true; }
  const area = document.createElement('textarea');
  area.value = text;
  area.style.position = 'fixed';
  area.style.opacity = '0';
  document.body.append(area);
  area.select();
  let ok = false;
  try { ok = document.execCommand('copy'); } catch (e) { ok = false; }
  area.remove();
  return ok;
}

function showOfficial(c) {
  const key = `${c.at}`;
  if (key === seenCount) return;
  // The official attendance (taken by Solin at 3/4 of the meeting), on top until OK.
  $('official-people').textContent = String(c.people);
  $('official-detail').textContent = fill(T.officialDetail, { d: c.devices });
  $('official').hidden = false;
  $('official-copy').textContent = T.copy;
  $('official-copy').onclick = () => { if (copyText(String(c.people))) $('official-copy').textContent = T.copied; };
  $('official-dismiss').onclick = () => { seenCount = key; $('official').hidden = true; };
}
// An optional beep when someone arrives in the lobby or raises a hand: off by
// default, remembered on this device. A short tone made here (nothing to download);
// the browser only lets it play after a tap, and switching it on is that tap.
const SOUND_KEY = 'solin-meeting:lobby-sound';
let audio = null, lobbySeen = null, handsSeen = null;
function soundOn() {
  try { return localStorage.getItem(SOUND_KEY) === '1'; } catch (e) { return false; }
}
function beep() {
  if (!audio) return;
  const osc = audio.createOscillator(), gain = audio.createGain(), t = audio.currentTime;
  osc.frequency.value = 880;
  gain.gain.setValueAtTime(0.0001, t);
  gain.gain.exponentialRampToValueAtTime(0.25, t + 0.02);
  gain.gain.exponentialRampToValueAtTime(0.0001, t + 0.35);
  osc.connect(gain).connect(audio.destination);
  osc.start(t);
  osc.stop(t + 0.4);
}
// One beep per update, however many arrived or raised a hand; the first view only
// learns who is already waiting or has a hand up.
function announce(lobby, hands) {
  const isNew = (list, seen) => seen !== null && list.some(a => !seen.has(a.device));
  const news = isNew(lobby, lobbySeen) || isNew(hands, handsSeen);
  lobbySeen = new Set(lobby.map(a => a.device));
  handsSeen = new Set(hands.map(a => a.device));
  if (news && soundOn()) beep();
}
$('lobby-sound').checked = soundOn();
$('lobby-sound').addEventListener('change', e => {
  try { localStorage.setItem(SOUND_KEY, e.target.checked ? '1' : '0'); } catch (err) { /* not remembered */ }
  if (e.target.checked) {
    audio = audio || new (window.AudioContext || window.webkitAudioContext)();
    audio.resume();
    beep();  // so the moderator hears what it sounds like
  }
});
// After a reload the browser needs a tap before any sound: the first tap anywhere.
document.addEventListener('pointerdown', () => {
  if (soundOn() && !audio) audio = new (window.AudioContext || window.webkitAudioContext)();
  if (audio) audio.resume();
}, { once: true });

$('lower-all').addEventListener('click', () => session.command('lower_all_hands'));
$('end-part').addEventListener('click', () => session.command('end_part'));
$('show-part').addEventListener('click', () => session.command('show_part'));

// Before the meeting: a countdown to the start (on the hall's clock, not the phone's).
let startsAt = 0, clockOffset = 0;
function tick() {
  const left = startsAt ? Math.ceil((startsAt - (Date.now() + clockOffset)) / 1000) : 0;
  $('before').hidden = left <= 0;
  document.body.classList.toggle('before-meeting', left > 0);
  if (beforeMeeting !== left > 0) { beforeMeeting = left > 0; if (lastView) render(lastView); }
  if (left <= 0) return;
  const h = Math.floor(left / 3600), mm = Math.floor(left / 60) % 60, ss = left % 60;
  const two = n => String(n).padStart(2, '0');
  $('countdown').textContent = h ? `${h}:${two(mm)}:${two(ss)}` : `${two(mm)}:${two(ss)}`;
}
fetch(`${document.body.dataset.base}/api/info`).then(r => r.json()).then(info => {
  if (!info.startsAt) return;
  startsAt = Date.parse(info.startsAt);
  clockOffset = info.now ? info.now * 1000 - Date.now() : 0;
  tick();
  setInterval(tick, 1000);
}).catch(() => { /* no countdown */ });

// More options (the ⋯ at the bottom): the microphone lock, out of the way.
function setOptionsOpen(open) {
  $('options').hidden = !open;
  $('more').setAttribute('aria-expanded', String(open));
}
$('more').setAttribute('aria-label', T.options);
$('more').title = T.options;
$('more').addEventListener('click', e => { e.stopPropagation(); setOptionsOpen($('options').hidden); });
document.addEventListener('click', e => {
  if (!$('options').hidden && !$('options').contains(e.target)) setOptionsOpen(false);
});
document.addEventListener('keydown', e => { if (e.key === 'Escape') setOptionsOpen(false); });

try {
  const profile = JSON.parse(localStorage.getItem('solin-meeting:profile') || 'null');
  if (profile && profile.name) $('name').value = profile.name;
} catch (e) { /* ignore */ }
if (!$('name').value) $('name').value = T.title;   // suggested; the moderator may type their own
$('login-form').addEventListener('submit', e => {
  e.preventDefault();
  const name = $('name').value.trim(), password = $('password').value.trim();
  if (!name || !password) { $('form-error').hidden = false; $('form-error').textContent = T.needBoth; return; }
  session.login(name, password);
});
