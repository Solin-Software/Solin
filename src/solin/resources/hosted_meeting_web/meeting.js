// Shared by the attendee, stage and moderator pages. Each page owns its media and retry policy.
'use strict';

const Meeting = (() => {
  const { base, group, program } = document.body.dataset;
  const protocol = location.protocol === 'https:' ? 'wss' : 'ws';
  const socketUrl = path => `${protocol}://${location.host}${base}/${path}`;

  function randomId(bytes) {
    const id = crypto.getRandomValues(new Uint8Array(bytes));
    return Array.from(id, b => b.toString(16).padStart(2, '0')).join('');
  }

  // A reconnect replaces this page's stale connection without displacing another tab.
  const page = randomId(16);
  function connect(connection, token) {
    connection.onconnected = () => connection.join(group, null, { type: 'token', token }, { page });
    try { connection.connect(socketUrl('ws')); } catch { connection.onclose(); }
  }

  return { base, group, randomId, socketUrl, connect, isProgram: stream => stream.username === program };
})();
