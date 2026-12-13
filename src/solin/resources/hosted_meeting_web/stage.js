// Solin hosted meeting — the stage page: raised hands in order, in large text for the
// platform, and everyone else present below them, small and faded. Read-only; the
// device is approved once by the operator (see staff.js).
'use strict';

const STRINGS = {
  en: { yourName: 'Your name', defaultName: 'Platform', password: 'Meeting password', continue: 'Continue',
        pending: 'Waiting for the operator to approve this device…', hands: 'Raised hands',
        empty: 'No hands raised.', lost: 'Reconnecting…',
        ended: 'The meeting has ended.', refused: 'The operator did not approve this device.',
        removed: 'This device is no longer approved.', wrongPassword: 'Wrong password. Check it and try again.',
        tooMany: 'Too many attempts. Wait a few minutes and try again.', needBoth: 'Type your name and the password.' },
  pt: { yourName: 'Seu nome', defaultName: 'Tribuna', password: 'Senha da reunião', continue: 'Continuar',
        pending: 'Aguardando o operador aprovar este aparelho…', hands: 'Mãos levantadas',
        empty: 'Nenhuma mão levantada.', lost: 'Reconectando…',
        ended: 'A reunião terminou.', refused: 'O operador não aprovou este aparelho.',
        removed: 'Este aparelho não está mais aprovado.', wrongPassword: 'Senha incorreta. Confira e tente de novo.',
        tooMany: 'Tentativas demais. Aguarde alguns minutos e tente de novo.', needBoth: 'Digite seu nome e a senha.' },
  es: { yourName: 'Su nombre', defaultName: 'Plataforma', password: 'Contraseña de la reunión', continue: 'Continuar',
        pending: 'Esperando que el operador apruebe este dispositivo…', hands: 'Manos levantadas',
        empty: 'Ninguna mano levantada.', lost: 'Reconectando…',
        ended: 'La reunión ha terminado.', refused: 'El operador no aprobó este dispositivo.',
        removed: 'Este dispositivo ya no está aprobado.', wrongPassword: 'Contraseña incorrecta. Revísela e inténtelo de nuevo.',
        tooMany: 'Demasiados intentos. Espere unos minutos e inténtelo de nuevo.', needBoth: 'Escriba su nombre y la contraseña.' },
};
const LANG = (navigator.language || 'en').slice(0, 2);
const T = STRINGS[LANG] || STRINGS.en;
const $ = id => document.getElementById(id);
for (const el of document.querySelectorAll('[data-t]')) if (T[el.dataset.t]) el.textContent = T[el.dataset.t];
document.documentElement.lang = STRINGS[LANG] ? LANG : 'en';
document.title = T.hands;

function show(view) {
  for (const v of ['login', 'pending', 'board']) $(`view-${v}`).hidden = v !== view;
}
function item(name) {
  const li = document.createElement('li');
  li.textContent = name;
  return li;
}

const session = StaffSession.start('stage', {
  login(reason) {
    show('login');
    $('form-error').hidden = !reason;
    $('form-error').textContent = reason === 'password' ? T.wrongPassword : reason ? T.tooMany : '';
  },
  pending() { $('state').textContent = ''; show('pending'); },
  ready() { $('state').textContent = ''; show('board'); },
  view(m) {
    show('board');
    $('state').textContent = m.ended ? T.ended : '';
    $('hands').replaceChildren(...m.hands.map(name => item(name)));
    $('empty').hidden = m.hands.length > 0;
    $('others').replaceChildren(...(m.others || []).map(name => item(name)));
  },
  message(type) { show(null); $('state').textContent = T[type] || ''; },
  offline() { $('state').textContent = T.lost; },
});

// This device is the platform's, not a person's: suggest that name (an attendee name saved on
// the device would be the wrong one here).
$('name').value = T.defaultName;
$('login-form').addEventListener('submit', e => {
  e.preventDefault();
  const name = $('name').value.trim(), password = $('password').value.trim();
  if (!name || !password) { $('form-error').hidden = false; $('form-error').textContent = T.needBoth; return; }
  session.login(name, password);
});
