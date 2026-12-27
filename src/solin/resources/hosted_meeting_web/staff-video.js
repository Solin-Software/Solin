// Solin hosted meeting — the meeting's video on the stage and moderator pages: a small
// picture in a corner, off until someone turns it on. Each device remembers its choice.
//
// It only watches, and every picture starts muted: these devices are often in the hall, where
// the sound would echo. A badge on the picture says so and turns the sound on, for that picture
// only: the choice is never remembered. It streams only while the picture is on screen: turned
// off, or with the page in the background, there is no connection and nothing is downloaded.
'use strict';

const StaffVideo = (() => {
  const el = id => document.getElementById(id);

  // requestToken asks the hall for a fresh join token, which arrives in token().
  function start(role, requestToken) {
    const KEY = `solin-meeting:video:${role}`;
    let on = false, approved = false;
    let conn = null, shown = '', timer = null, attempt = 0;
    let muted = true;
    const voices = new Map();
    try { on = localStorage.getItem(KEY) === '1'; } catch (e) { /* not remembered */ }

    function note(text) {
      el('meeting-video-note').textContent = text;
    }
    // The program leaves out remote speakers, whose voices arrive as streams of their own.
    const players = () => [el('meeting-video-picture'), ...voices.values()];
    function setMuted(value) {
      muted = value;
      for (const player of players()) player.muted = value;
      drawSound();
    }
    function play(player) {
      player.play().catch(e => {
        // Muted media may always play; a sound the browser blocks waits for another tap.
        if (e.name === 'NotAllowedError') setMuted(true);
      });
    }
    function addVoice(id, ms) {
      let voice = voices.get(id);
      if (!voice) {
        voice = document.createElement('audio');
        voice.hidden = true;
        voice.muted = muted;
        document.body.appendChild(voice);
        voices.set(id, voice);
      }
      if (voice.srcObject !== ms) voice.srcObject = ms;
      play(voice);
    }
    function removeVoice(id) {
      const voice = voices.get(id);
      if (!voice) return;
      voices.delete(id);
      voice.srcObject = null;
      voice.remove();
    }
    function dropMedia() {
      clear();
      for (const id of [...voices.keys()]) removeVoice(id);
    }
    function drawSound() {
      const { srcObject } = el('meeting-video-picture');
      const button = el('meeting-video-sound'), action = muted ? T.unmute : T.mute;
      button.hidden = !srcObject;
      button.classList.toggle('on', !muted);
      button.title = action;
      button.setAttribute('aria-label', muted ? `${T.muted}. ${action}` : action);
    }
    // Whatever ends a picture mutes it, so the next one never makes a sound by itself.
    function clear() {
      shown = '';
      el('meeting-video-picture').srcObject = null;
      setMuted(true);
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
      dropMedia();
      if (old) { try { old.close(); } catch (e) { /* already closed */ } }
    }

    function token(value) {
      if (!wanted() || conn) return;  // no longer shown, or already connected, meanwhile
      const c = conn = new ServerConnection();
      c.onjoined = function (kind) {
        if (c !== conn) return;
        if (kind === 'fail') { c.close(); return; }
        if (kind !== 'join') return;
        attempt = 0;
        note(T.noVideo);  // behind the picture, once there is one
        Meeting.request(this, ['audio', 'video']);
      };
      c.ondownstream = function (stream) {
        if (!Meeting.isProgram(stream)) {
          stream.ondowntrack = (track, transceiver, ms) => { if (c === conn) addVoice(stream.id, ms); };
          stream.onclose = () => { if (c === conn) removeVoice(stream.id); };
          return;
        }
        stream.ondowntrack = (track, transceiver, ms) => {
          if (c !== conn) return;
          shown = stream.id;
          const v = el('meeting-video-picture');
          if (v.srcObject !== ms) v.srcObject = ms;
          drawSound();
          play(v);
        };
        stream.onclose = () => { if (c === conn && shown === stream.id) clear(); };
      };
      c.onclose = function () {
        if (c !== conn) return;
        conn = null;
        dropMedia();
        note(T.connecting);
        timer = setTimeout(connect, Math.min(8000, 500 * 2 ** attempt++));
      };
      Meeting.connect(c, value);
    }

    document.addEventListener('visibilitychange', () => {
      if (document.visibilityState === 'visible') connect(); else disconnect();
    });
    el('meeting-video-sound').addEventListener('click', () => {
      setMuted(!muted);
      players().forEach(play);
    });
    // Also when the browser's own controls change it.
    el('meeting-video-picture').addEventListener('volumechange', e => {
      if (e.target.muted !== muted) setMuted(e.target.muted);
    });
    draw();
    drawSound();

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
