// Solin hosted meeting — the stage page: raised hands in order, in large text for the
// platform, and everyone else present below them, small and faded. Read-only; the
// device is approved once by the operator (see staff.js).
'use strict';

const T = JSON.parse(document.body.dataset.texts);
const $ = id => document.getElementById(id);

function show(view) {
  for (const v of ['login', 'pending', 'board']) $(`view-${v}`).hidden = v !== view;
}
function item(name) {
  const li = document.createElement('li');
  li.textContent = name;
  return li;
}
function hand(name) {
  const li = document.createElement('li'), label = document.createElement('span');
  label.textContent = name;
  li.innerHTML = Meeting.HAND_ICON;
  li.prepend(label);
  return li;
}

const session = StaffSession.start('stage', {
  login(reason) {
    video.stop();
    show('login');
    $('form-error').hidden = !reason;
    $('form-error').textContent = reason === 'password' ? T.wrongPassword : reason ? T.tooMany : '';
  },
  pending() { $('state').textContent = ''; show('pending'); },
  ready() { $('state').textContent = ''; show('board'); video.ready(); },
  video(token) { video.token(token); },
  view(m) {
    show('board');
    $('state').textContent = m.ended ? T.ended : '';
    $('hands').replaceChildren(...m.hands.map(hand));
    $('empty').hidden = m.hands.length > 0;
    $('others').replaceChildren(...(m.others || []).map(name => item(name)));
  },
  message(type) { video.stop(); show(null); $('state').textContent = T[type] || ''; },
});

// The meeting's video, small in the corner (see staff-video.js).
const video = StaffVideo.start('stage', () => session.requestVideo());
function labelVideo() {
  const text = video.on ? T.hideVideo : T.showVideo;
  $('video-toggle').title = text;
  $('video-toggle').setAttribute('aria-label', text);
}
labelVideo();
$('video-toggle').addEventListener('click', () => { video.set(!video.on); labelVideo(); });

// This device is the platform's, not a person's: suggest that name (an attendee name saved on
// the device would be the wrong one here).
$('name').value = T.defaultName;
$('login-form').addEventListener('submit', e => {
  e.preventDefault();
  const name = $('name').value.trim(), password = $('password').value.trim();
  if (!name || !password) { $('form-error').hidden = false; $('form-error').textContent = T.needBoth; return; }
  session.login(name, password);
});
