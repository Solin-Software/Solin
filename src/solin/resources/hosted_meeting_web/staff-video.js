// Solin hosted meeting — the meeting's video on the stage and moderator pages: a small
// picture in a corner, off until someone turns it on. Each device remembers its choice.
//
// It only watches, and always without sound: these devices are often in the hall, where the
// sound would echo. It streams only while the picture is on screen: turned off, or with the
// page in the background, there is no connection and nothing is downloaded.
'use strict';

const StaffVideo = (() => {
  const BASE = document.body.dataset.base;
  const SLUG = BASE.split('/').filter(Boolean).pop().toLowerCase().replace(/[\s_.-]/g, '');
  const PROGRAM_USER = 'Solin program';
  const el = id => document.getElementById(id);

  // requestToken asks the hall for a fresh join token, which arrives in token().
  function start(role, requestToken) {
    const KEY = `solin-meeting:video:${role}`;
    // The hall retires a stale connection only for its own page.
    const PAGE = Array.from(crypto.getRandomValues(new Uint8Array(16)), b => b.toString(16).padStart(2, '0')).join('');
    let on = false, approved = false;
    let conn = null, shown = '', timer = null, attempt = 0;
    try { on = localStorage.getItem(KEY) === '1'; } catch (e) { /* not remembered */ }

    function note(text) {
      el('meeting-video-note').textContent = text;
    }
    function clear() {
      shown = '';
      el('meeting-video-picture').srcObject = null;
    }
    function draw() {
      el('meeting-video').hidden = !on;
      document.body.classList.toggle('with-video', on);
    }

    const wanted = () => on && approved && document.visibilityState === 'visible';

    function connect() {
      clearTimeout(timer);
      timer = null;
      if (!wanted() || conn) return;
      note(T.connecting);
      requestToken();
    }
    function disconnect() {
      clearTimeout(timer);
      timer = null;
      attempt = 0;
      const old = conn;
      conn = null;
      clear();
      if (old) { try { old.close(); } catch (e) { /* already closed */ } }
    }

    function token(value) {
      if (!wanted() || conn) return;  // no longer shown, or already connected, meanwhile
      const c = conn = new ServerConnection();
      c.onconnected = function () { this.join(SLUG, null, { type: 'token', token: value }, { page: PAGE }); };
      c.onjoined = function (kind) {
        if (c !== conn) return;
        if (kind === 'fail') { c.close(); return; }
        if (kind !== 'join') return;
        attempt = 0;
        note(T.noVideo);  // behind the picture, once there is one
        // Never sound, nor the part-holders' own cameras (they are in the program).
        this.request({ '': ['video'] });
      };
      c.ondownstream = function (stream) {
        if (stream.username !== PROGRAM_USER) return;
        stream.ondowntrack = (track, transceiver, ms) => {
          if (c !== conn) return;
          shown = stream.id;
          const v = el('meeting-video-picture');
          if (v.srcObject !== ms) v.srcObject = ms;
          v.play().catch(() => { /* muted video may always play */ });
        };
        stream.onclose = () => { if (c === conn && shown === stream.id) clear(); };
      };
      c.onclose = function () {
        if (c !== conn) return;
        conn = null;
        clear();
        note(T.connecting);
        timer = setTimeout(connect, Math.min(8000, 500 * 2 ** attempt++));
      };
      const proto = location.protocol === 'https:' ? 'wss' : 'ws';
      try { c.connect(`${proto}://${location.host}${BASE}/ws`); } catch (e) { c.onclose(); }
    }

    document.addEventListener('visibilitychange', () => {
      if (document.visibilityState === 'visible') connect(); else disconnect();
    });
    draw();

    return {
      get on() { return on; },
      set(value) {
        on = value;
        try { localStorage.setItem(KEY, on ? '1' : '0'); } catch (e) { /* not remembered */ }
        draw();
        if (on) connect(); else disconnect();
      },
      // This device may watch (again); a video already playing carries on.
      ready() { approved = true; connect(); },
      // It may not any more: signed out, removed, or the meeting ended.
      stop() { approved = false; disconnect(); },
      token,
    };
  }

  return { start };
})();
