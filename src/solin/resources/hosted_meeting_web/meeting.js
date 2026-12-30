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

  const HAND_ICON = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M23 5.5V20c0 2.2-1.8 4-4 4h-7.3c-1.08 0-2.1-.43-2.85-1.19L1 14.83s1.26-1.23 1.3-1.25c.22-.19.49-.29.79-.29.22 0 .42.06.6.16.04.01 4.31 2.46 4.31 2.46V4c0-.83.67-1.5 1.5-1.5S11 3.17 11 4v7h1V1.5c0-.83.67-1.5 1.5-1.5S15 .67 15 1.5V11h1V2.5c0-.83.67-1.5 1.5-1.5s1.5.67 1.5 1.5V11h1V5.5c0-.83.67-1.5 1.5-1.5s1.5.67 1.5 1.5z"/></svg>';

  return { HAND_ICON, base, group, page, randomId, socketUrl, connect, request, participantLabel,
           isProgram: stream => stream.username === program };
})();
