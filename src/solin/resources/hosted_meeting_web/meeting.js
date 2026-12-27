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

  // Part-holders' cameras go up under their own label: the hall puts them in the
  // program, so nobody downloads them separately (Galene matches a stream's label
  // first, then '').
  // Each part-holder's camera carries its slot ("participant-1"), so the hall's bridge
  // puts it in the scene box made for that slot.
  const PARTICIPANT_LABEL = 'participant';
  const participantLabel = slot => `${PARTICIPANT_LABEL}-${slot}`;
  function request(connection, kinds) {
    const wanted = { '': kinds, [PARTICIPANT_LABEL]: [] };
    for (const slot of [1, 2, 3, 4]) wanted[participantLabel(slot)] = [];
    connection.request(wanted);
  }

  return { base, group, randomId, socketUrl, connect, request, participantLabel,
           isProgram: stream => stream.username === program };
})();
