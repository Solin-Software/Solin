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
    let timer = null, lost = false;

    async function online() {
      if (!navigator.onLine) return false;
      const abort = new AbortController();
      const timeout = setTimeout(() => abort.abort(), 5000);
      try {
        return (await fetch('/healthz', { cache: 'no-store', signal: abort.signal })).ok;
      } catch (e) {
        return false;
      } finally {
        clearTimeout(timeout);
      }
    }
    async function explain() {
      const text = await online() ? T.lostMeeting : T.lostDevice;
      if (lost && cause.textContent !== text) cause.textContent = text;
    }
    return {
      // On every failed attempt: the cause may change.
      show() {
        if (!lost) {
          lost = true;
          cause.textContent = '';
          timer = setTimeout(() => { card.hidden = false; document.body.classList.add('disconnected'); }, SHOW_AFTER_MS);
        }
        explain();
      },
      hide() {
        lost = false;
        clearTimeout(timer);
        card.hidden = true;
        document.body.classList.remove('disconnected');
      },
    };
  })();

  // ── the session ─────────────────────────────────────────────────────────
  // ui: { login(reason), pending(), ready(), view(msg), video(token), message(type, msg) }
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
    const PING_MS = 10000, ANSWER_MS = 8000, OPEN_MS = 10000;
    let ws = null, retry = 0, closedForGood = false;
    let pinging = null, silence = null, retrying = null;
    const send = msg => { if (ws && ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify(msg)); };

    async function sign(socket, challenge) {
      const pair = await keyPair(role);
      const data = new TextEncoder().encode(`solin-meeting-device:${challenge}`);
      const sig = await crypto.subtle.sign({ name: 'ECDSA', hash: 'SHA-256' }, pair.privateKey, data);
      if (socket === ws) send({ type: 'proof', signature: b64(sig) });
    }

    function expectAnswer(ms) {
      if (silence === null) silence = setTimeout(dropped, ms);
    }
    function answered() {
      clearTimeout(silence);
      silence = null;
    }
    function ping() {
      if (!ws || ws.readyState !== WebSocket.OPEN) return;
      send({ type: 'ping' });
      expectAnswer(ANSWER_MS);
    }
    // The connection closed, or is as good as closed: closing a dead one can take minutes.
    function dropped() {
      const old = ws;
      ws = null;
      clearInterval(pinging);
      answered();
      if (old) {
        old.onopen = old.onmessage = old.onclose = null;
        old.close();
      }
      if (closedForGood) return;
      connectionAlert.show();
      clearTimeout(retrying);
      retrying = setTimeout(connect, Math.min(8000, 500 * 2 ** retry++));
    }

    function connect() {
      clearTimeout(retrying);
      retrying = null;
      ws = new WebSocket(Meeting.socketUrl('api/staff'));
      expectAnswer(OPEN_MS);
      ws.onopen = () => {
        retry = 0;
        pinging = setInterval(ping, PING_MS);
        ws.send(JSON.stringify({ type: 'hello', role, device: saved.device, secret: useKey ? '' : saved.secret }));
      };
      ws.onmessage = async e => {
        answered();
        connectionAlert.hide();
        const m = JSON.parse(e.data);
        switch (m.type) {
          case 'pong': break;
          case 'login': ui.login(m.reason || ''); break;
          case 'pending': ui.pending(); break;
          case 'challenge': await sign(e.currentTarget, m.challenge); break;
          case 'ready': ui.ready(); break;
          case 'view': ui.view(m); break;
          case 'video': ui.video(m.token); break;
          case 'refused': case 'removed': case 'ended':
            // Only the session ends here. Another tab may already have a new
            // approval for the same browser key when this notice arrives.
            closedForGood = true;
            ui.message(m.type, m);
            break;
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
    return { login, command: (name, ...args) => send({ type: 'command', name, args }),
             requestVideo: () => send({ type: 'video' }) };
  }

  return { start };
})();
