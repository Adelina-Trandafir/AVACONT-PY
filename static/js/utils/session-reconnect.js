// slice VC04-08: reconnecting after the session ran out WITHOUT leaving the page.
//
// One full-screen modal dialog asks for the same sign-in as the portal (password, then the mailed code) while the form, the
// grids and the open dialogs stay mounted behind it. Whoever notices the expiry (the session timer, any request answered 401,
// a save) calls sessionLost(): every caller gets the SAME promise, so there is one dialog however many notice at once.
// It resolves true once the SAME account has a live session with the SAME unit open (and the page's own check passed),
// false when the page is left for good. While it waits, `app:session-lost` tells the page's background work to stop and
// `app:session-resumed` tells it to start again. A page that did not call configureSessionReconnect keeps the old exit.
import { DialogButton } from '../components/dialog-button/dialog-button.js';
import { confirmBox } from './confirm-box.js';

const TOKEN_KEY = 'kbot-portal-token';
const TRUST_KEY = 'kbot-portal-trust';
export const SESSION_LOST = 'app:session-lost';
export const SESSION_RESUMED = 'app:session-resumed';
const NETWORK = 'Serverul nu răspunde. Verificați conexiunea și reîncercați.';
const ACCOUNT_KEPT = 'Datele din pagină rămân neschimbate.';

let k_config = null;   // { identity: () => ({ email, unit }), verify: async (token) => string | null, giveUp: () => void }
let k_waiting = null;  // the one open reconnection

export function configureSessionReconnect(k_options) { k_config = k_options; }
export const isSessionReconnectConfigured = () => k_config !== null;
export const isSessionLost = () => k_waiting !== null;

// A request answered 401: wait for the reconnect dialog. true = signed in again (the caller repeats a READ once; a write is left to the
// operator, with RESUMED_MESSAGE); false = no reconnect is available or the page was left.
export const SESSION_RESUMED_REASON = 'SESSION_RESUMED';
export const RESUMED_MESSAGE = 'Sesiunea a fost reluată. Operațiunea nu a fost trimisă; repetați-o.';
export async function waitForReconnect(k_status) {
  return k_status === 401 && isSessionReconnectConfigured() ? sessionLost() : false;
}

export function sessionLost() {
  if (!k_config) return Promise.resolve(false);
  k_waiting ||= openReconnect().finally(() => { k_waiting = null; });
  return k_waiting;
}

async function openReconnect() {
  const k_identity = k_config.identity();
  window.dispatchEvent(new Event(SESSION_LOST));
  const k_back = await runDialog(k_identity);
  if (k_back) window.dispatchEvent(new Event(SESSION_RESUMED));
  return k_back;
}

function readTrust() {
  try { return window.localStorage.getItem(TRUST_KEY) || ''; } catch (k_error) { console.error('[reconnect] localStorage is blocked', k_error); return ''; }
}
function writeTrust(k_value) {
  try { if (k_value) window.localStorage.setItem(TRUST_KEY, k_value); } catch (k_error) { console.error('[reconnect] localStorage is blocked', k_error); }
}
function writeToken(k_value) {
  try { window.sessionStorage.setItem(TOKEN_KEY, k_value); } catch (k_error) { console.error('[reconnect] sessionStorage is blocked', k_error); throw k_error; }
}

// One call to the portal -> {ok, status, data}. `token` is the NEW session: it is stored only after the checks passed.
async function call(k_method, k_path, k_body, k_token) {
  const k_headers = { Accept: 'application/json' };
  if (k_token) k_headers['X-Portal-Token'] = k_token;
  if (k_body !== undefined) k_headers['Content-Type'] = 'application/json';
  try {
    const k_response = await fetch(k_path, { method: k_method, headers: k_headers, cache: 'no-store', body: k_body === undefined ? undefined : JSON.stringify(k_body) });
    return { ok: k_response.ok, status: k_response.status, data: await k_response.json().catch(() => ({})) };
  } catch (k_error) {
    console.error(`[reconnect] ${k_method} ${k_path} did not reach the server`, k_error);
    return { ok: false, status: 0, data: { error: NETWORK, reason: 'NETWORK' } };
  }
}

// The new session is accepted only for the same account, with the same unit open, and when the page's own check agrees.
// Anything else closes the new session again, so the page stays locked and nobody else is left signed in.
async function admit(k_token, k_identity) {
  const k_reject = async (k_text) => { await call('POST', '/api/portal/logout', undefined, k_token); return k_text; };
  const k_me = await call('GET', '/api/portal/me', undefined, k_token);
  if (!k_me.ok) return k_me.data.error || 'Contul nu a putut fi verificat. Reîncercați.';
  if (k_identity.email && String(k_me.data.email || '').toLowerCase() !== String(k_identity.email).toLowerCase()) {
    return k_reject(`Ați intrat cu alt cont decât cel în care lucrați (${k_identity.email}). ${ACCOUNT_KEPT}`);
  }
  if (k_identity.unit && k_me.data.db_name !== k_identity.unit) {
    if (!(k_me.data.units || []).some((k_unit) => k_unit.DC === k_identity.unit)) {
      return k_reject(`Contul nu mai are acces la unitatea în care lucrați. ${ACCOUNT_KEPT}`);
    }
    const k_opened = await call('POST', '/api/portal/unit', { db_name: k_identity.unit }, k_token);
    if (!k_opened.ok) return k_reject(`${k_opened.data.error || 'Unitatea nu a putut fi redeschisă.'} ${ACCOUNT_KEPT}`);
  }
  const k_refusal = await k_config.verify?.(k_token);
  if (k_refusal) return k_reject(`${k_refusal} ${ACCOUNT_KEPT}`);
  writeToken(k_token);
  return null;
}

const styled = new WeakSet();
function ensureStyle() {
  if (styled.has(document)) return; styled.add(document);
  for (const k_href of ['/static/js/components/dialog-button/dialog-button.css', '/static/css/confirm-box.css', '/static/css/session-reconnect.css']) {
    const k_link = document.createElement('link'); k_link.rel = 'stylesheet'; k_link.href = k_href;
    document.head.append(k_link);
  }
}

const field = (k_id, k_label, k_input) => {
  const k_wrap = document.createElement('div'); k_wrap.className = 'session-reconnect__field';
  const k_caption = document.createElement('label'); k_caption.htmlFor = k_id; k_caption.textContent = k_label;
  k_input.id = k_id; k_wrap.append(k_caption, k_input);
  return k_wrap;
};
const makeInput = (k_type, k_attributes) => Object.assign(document.createElement('input'), { type: k_type, ...k_attributes });

function runDialog(k_identity) {
  ensureStyle();
  return new Promise((k_resolve) => {
    const k_dialog = document.createElement('dialog');
    k_dialog.className = 'confirm-box session-reconnect';
    k_dialog.setAttribute('aria-label', 'Sesiunea a expirat');
    const k_header = document.createElement('header'), k_title = document.createElement('h2');
    k_title.textContent = 'Sesiunea a expirat'; k_header.append(k_title);
    const k_form = document.createElement('form'); k_form.noValidate = true;
    const k_intro = document.createElement('p'); k_intro.className = 'session-reconnect__text';
    k_intro.textContent = 'Formularul și datele introduse au rămas în pagină. Autentificați-vă cu același cont ca să continuați.';
    const k_email = makeInput('email', { value: k_identity.email || '', readOnly: Boolean(k_identity.email), autocomplete: 'username', maxLength: 80 });
    const k_password = makeInput('password', { autocomplete: 'current-password', maxLength: 128 });
    const k_code = makeInput('text', { inputMode: 'numeric', autocomplete: 'one-time-code', maxLength: 6 });
    const k_login = document.createElement('div'); k_login.append(field('sr-email', 'E-mail', k_email), field('sr-parola', 'Parola', k_password));
    const k_codeStep = document.createElement('div'); k_codeStep.hidden = true;
    const k_codeText = document.createElement('p'); k_codeText.className = 'session-reconnect__text';
    k_codeStep.append(k_codeText, field('sr-cod', 'Cod', k_code));
    const k_message = document.createElement('p'); k_message.className = 'session-reconnect__error'; k_message.setAttribute('role', 'alert'); k_message.hidden = true;
    const k_footer = document.createElement('footer');
    const k_leave = new DialogButton(null, { kind: 'cancel', label: 'Ies din aplicație' }).element;
    const k_back = new DialogButton(null, { kind: 'ok2', label: 'Înapoi' }).element; k_back.hidden = true;
    const k_go = new DialogButton(null, { kind: 'ok1', label: 'Continuă' }).element; k_go.type = 'submit';
    k_footer.append(k_leave, k_back, k_go);
    k_form.append(k_intro, k_login, k_codeStep, k_message, k_footer);
    k_dialog.append(k_header, k_form);

    let k_pending = '', k_busy = false, k_done = false;
    const say = (k_text) => { k_message.textContent = k_text || ''; k_message.hidden = !k_text; };
    const step = (k_name) => {
      const k_isCode = k_name === 'code';
      k_login.hidden = k_isCode; k_codeStep.hidden = !k_isCode; k_back.hidden = !k_isCode;
      k_go.textContent = k_isCode ? 'Intră' : 'Continuă';
      (k_isCode ? k_code : (k_email.readOnly ? k_password : k_email)).focus();
    };
    const finish = (k_result) => {
      if (k_done) return; k_done = true;
      document.removeEventListener('keydown', k_guard, true);
      window.removeEventListener('app:session-expired', k_exited);
      if (k_dialog.open) k_dialog.close();
      k_dialog.remove(); k_resolve(k_result);
    };
    const k_exited = () => finish(false);
    // Escape never closes it: the page stays locked until the sign-in succeeds or the application is left.
    const k_guard = (k_event) => { if (k_event.key === 'Escape') k_event.preventDefault(); };
    k_dialog.addEventListener('cancel', (k_event) => k_event.preventDefault());
    document.addEventListener('keydown', k_guard, true);
    window.addEventListener('app:session-expired', k_exited, { once: true });

    const accept = async (k_token) => {
      const k_refusal = await admit(k_token, k_identity);
      if (k_refusal) { say(k_refusal); step('login'); k_password.value = ''; k_pending = ''; return; }
      finish(true);
    };
    const submit = async () => {
      if (k_busy) return;
      say('');
      k_busy = true; k_go.disabled = true;
      try {
        if (!k_codeStep.hidden) {
          const k_cod = k_code.value.trim();
          if (!k_cod) { say('Introduceți codul primit pe e-mail.'); return; }
          const k_answer = await call('POST', '/api/portal/verifica', { pending: k_pending, cod: k_cod });
          if (!k_answer.ok) {
            say(k_answer.data.error || 'Codul nu a putut fi verificat. Reîncercați.');
            if (['COD_EXPIRAT', 'COD_EPUIZAT', 'RATE_LIMITED'].includes(k_answer.data.reason)) { k_pending = ''; step('login'); }
            return;
          }
          writeTrust(k_answer.data.trust);
          await accept(k_answer.data.token);
          return;
        }
        const k_mail = k_email.value.trim(), k_pass = k_password.value;
        if (!k_mail || !k_pass) { say('Introduceți adresa de e-mail și parola.'); return; }
        const k_answer = await call('POST', '/api/portal/login', { email: k_mail, parola: k_pass, trust: readTrust() });
        if (!k_answer.ok) { say(k_answer.data.error || 'Autentificarea nu a reușit. Reîncercați.'); return; }
        k_password.value = '';
        if (k_answer.data.token) { await accept(k_answer.data.token); return; }   // the code of the last hour is still good in this browser
        k_pending = k_answer.data.pending; k_codeText.textContent = `Am trimis un cod din 6 cifre la ${k_answer.data.email_masked}.`;
        k_code.value = ''; step('code');
      } catch (k_error) {
        console.error('[reconnect] sign-in failed', k_error);
        say(k_error.message || 'Autentificarea nu a reușit. Reîncercați.');
      } finally { k_busy = false; k_go.disabled = false; }
    };
    k_form.addEventListener('submit', (k_event) => { k_event.preventDefault(); void submit(); });
    k_back.addEventListener('click', () => { if (!k_busy) { k_pending = ''; say(''); step('login'); } });
    k_leave.addEventListener('click', async () => {
      if (k_busy) return;
      const k_sure = await confirmBox('Dacă părăsiți aplicația, datele nesalvate din formular se pierd.',
        { title: 'Ieșire din aplicație', yes: 'Ies din aplicație', no: 'Rămân aici', warning: true });
      if (!k_sure) return;
      finish(false); k_config.giveUp();
    });

    document.body.append(k_dialog); k_dialog.showModal(); step('login');
  });
}
