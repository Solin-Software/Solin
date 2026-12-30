// Solin hosted meeting — sign-in shared by the stage page and the moderator page.
//
// The first time, the page asks for a name and the meeting password, and waits until
// the operator approves this device. Approved devices are remembered:
//   * moderators keep an ECDSA P-256 key pair in IndexedDB, created non-extractable,
//     and sign a fresh challenge on every visit (a copied link, cookie or password is
//     useless on another device). Without a secure context (plain HTTP on the hall
//     network) WebCrypto is unavailable, so they fall back to a random secret;
//   * the stage page keeps a random secret (it is read-only).
'use strict';

const StaffSession = (() => {
  const DB = 'solin-meeting-devices';

  const b64 = buf => btoa(String.fromCharCode(...new Uint8Array(buf)));

  // ── key pair in IndexedDB (moderators) ──────────────────────────────────
  function idb(mode, fn) {
    return new Promise((resolve, reject) => {
      const open = indexedDB.open(DB, 1);
      open.onupgradeneeded = () => open.result.createObjectStore('keys');
      open.onerror = () => reject(open.error);
      open.onsuccess = () => {
        const tx = open.result.transaction('keys', mode);
        const req = fn(tx.objectStore('keys'));
        tx.oncomplete = () => resolve(req && req.result);
        tx.onerror = () => reject(tx.error);
      };
    });
  }
  async function keyPair(role) {
    let pair = await idb('readonly', store => store.get(role)).catch(() => null);
    if (!pair) {
      pair = await crypto.subtle.generateKey({ name: 'ECDSA', namedCurve: 'P-256' }, false, ['sign', 'verify']);
      await idb('readwrite', store => store.put(pair, role));
    }
    return pair;
  }

  // ── lost connection ─────────────────────────────────────────────────────
  // A card nobody can miss, saying where to look: this device's internet, or the meeting's
  // computer. Whatever answers for this address (the hub, or Solin on the hall's network) has
  // /healthz, so if that works and the meeting does not, the problem is on the other side.
  const SHOW_AFTER_MS = 1000;   // a brief drop that heals by itself is not worth an alarm
  const connectionAlert = (() => {
    const card = document.getElementById('connection-alert');
    const cause = document.getElementById('connection-cause');
    let timer = null, probe = null;

    async function explain() {
      probe?.abort();
      const current = new AbortController();
      probe = current;
      const timeout = setTimeout(() => current.abort(), 5000);
      let reachable = false;
      try {
        reachable = navigator.onLine && (await fetch('/healthz', { cache: 'no-store', signal: current.signal })).ok;
      } catch (e) {
        // No response, or this attempt was superseded.
      } finally {
        clearTimeout(timeout);
      }
      if (probe !== current) return;
      probe = null;
      const text = reachable ? T.lostMeeting : T.lostDevice;
      if (cause.textContent !== text) cause.textContent = text;
    }
    return {
      // On every failed attempt: the cause may change.
      show() {
        if (timer === null) {
          cause.textContent = '';
          timer = setTimeout(() => { card.hidden = false; document.body.classList.add('disconnected'); }, SHOW_AFTER_MS);
        }
        explain();
      },
      hide() {
        if (timer === null) return;
        probe?.abort();
        probe = null;
        clearTimeout(timer);
        timer = null;
        card.hidden = true;
        document.body.classList.remove('disconnected');
      },
    };
  })();

  // ── the session ─────────────────────────────────────────────────────────
  // ui: { login(reason), pending(), ready(), view(msg), video(token), message(type, msg), offline?() }
  function start(role, ui) {
    const storeKey = `solin-meeting-device:${role}`;
    const useKey = role === 'moderator' && !!(window.crypto && crypto.subtle && window.indexedDB);
    let saved = {};
    try { saved = JSON.parse(localStorage.getItem(storeKey) || 'null') || {}; } catch (e) { saved = {}; }
    if (!saved.device) saved.device = Meeting.randomId(16);
    if (!useKey && !saved.secret) saved.secret = Meeting.randomId(24);
    const save = () => { try { localStorage.setItem(storeKey, JSON.stringify(saved)); } catch (e) { /* ignore */ } };
    save();

    // A connection can die without the browser noticing (a router that lost its internet), so
    // the page asks for an answer now and then and gives up on a silent one.
    const PING_MS = 10000, ANSWER_MS = 8000, SESSION_MS = 10000;
    let ws = null, retry = 0, closedForGood = false, screen = null;
    let pinging = null, silence = null, retrying = null, handshake = null;
    const send = msg => { if (ws && ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify(msg)); };

    async function sign(socket, challenge) {
      const pair = await keyPair(role);
      const data = new TextEncoder().encode(`solin-meeting-device:${challenge}`);
      const sig = await crypto.subtle.sign({ name: 'ECDSA', hash: 'SHA-256' }, pair.privateKey, data);
      if (socket === ws) send({ type: 'proof', signature: b64(sig) });
    }

    // A pong proves the path works even while the moderator is still proving its key.
    // Keep a separate deadline until the server tells us which screen to show.
    function expectSession() {
      clearTimeout(handshake);
      handshake = setTimeout(dropped, SESSION_MS);
    }
    function setScreen(type) {
      screen = type;
      clearTimeout(handshake);
      handshake = null;
      retry = 0;
      connectionAlert.hide();
    }
    function ping() {
      if (!ws || ws.readyState !== WebSocket.OPEN) return;
      send({ type: 'ping' });
      if (silence === null) silence = setTimeout(dropped, ANSWER_MS);
    }
    // The connection closed, or is as good as closed: closing a dead one can take minutes.
    function dropped() {
      const old = ws;
      ws = null;
      clearInterval(pinging);
      clearTimeout(handshake);
      clearTimeout(silence);
      silence = null;
      screen = null;
      if (old) {
        old.onopen = old.onmessage = old.onclose = null;
        old.close();
      }
      if (closedForGood) return;
      ui.offline?.();
      connectionAlert.show();
      clearTimeout(retrying);
      retrying = setTimeout(connect, Math.min(8000, 500 * 2 ** retry++));
    }

    function connect() {
      clearTimeout(retrying);
      retrying = null;
      ws = new WebSocket(Meeting.socketUrl('api/staff'));
      expectSession();
      ws.onopen = () => {
        pinging = setInterval(ping, PING_MS);
        send({ type: 'hello', role, page: Meeting.page, device: saved.device, secret: useKey ? '' : saved.secret });
      };
      ws.onmessage = e => {
        clearTimeout(silence);
        silence = null;
        const m = JSON.parse(e.data);
        switch (m.type) {
          case 'pong': return;
          case 'challenge': {
            const socket = e.currentTarget;
            expectSession();
            sign(socket, m.challenge).catch(() => { if (socket === ws) dropped(); });
            return;
          }
          case 'ready': expectSession(); ui.ready(); return;
          case 'video': ui.video(m.token); return;
          case 'login': ui.login(m.reason || ''); setScreen(m.type); return;
          case 'pending': ui.pending(); setScreen(m.type); return;
          case 'view': ui.view(m); setScreen(m.type); return;
          case 'refused': case 'removed': case 'ended':
            // Only the session ends here. Another tab may already have a new
            // approval for the same browser key when this notice arrives.
            closedForGood = true;
            ui.message(m.type, m);
            setScreen(m.type);
            return;
          default: ui.message(m.type, m);
        }
      };
      ws.onclose = dropped;
    }

    async function login(name, password) {
      let keyKind = 'secret', key = saved.secret;
      if (useKey) {
        const pair = await keyPair(role);
        keyKind = 'ecdsa';
        key = b64(await crypto.subtle.exportKey('spki', pair.publicKey));
      }
      send({ type: 'login', name, password, keyKind, key });
    }

    // The device's network changed: check at once, or stop waiting for the next attempt.
    window.addEventListener('offline', ping);
    window.addEventListener('online', () => { if (retrying !== null) connect(); else ping(); });

    connect();
    return {
      login,
      command(name, ...args) { if (screen === 'view') send({ type: 'command', name, args }); },
      requestVideo: () => send({ type: 'video' }),
    };
  }

  return { start };
})();
