import { dinBase64url } from './passkey.js';

const CALE = '/kbot-mobil/';

// The permission step waits for the user's answer, so it gets a longer limit.
const PERMISSION_LIMIT_MS = 60000;
const STEP_LIMIT_MS = 20000;

// The steps of the last activation, kept for the phone report.
const TRACE_KEY = 'kbot-mobil-push-trace';
let activationTrace = [];

function traceStep(v_step, v_result) {
  activationTrace.push({ at: new Date().toISOString(), step: v_step, result: v_result });
  try {
    localStorage.setItem(TRACE_KEY, JSON.stringify(activationTrace));
  } catch (v_error) {
    console.warn('KbotMobil: the activation steps could not be stored.', v_error.name);
  }
}

export function readActivationTrace() {
  return activationTrace.length ? activationTrace : JSON.parse(localStorage.getItem(TRACE_KEY) ?? '[]');
}

// A phone step that never answers would keep every control of the page disabled.
async function withTimeLimit(v_step, v_limit_ms, v_message) {
  let timer;
  const expired = new Promise((v_resolve, v_reject) => {
    timer = window.setTimeout(() => {
      const error = new Error(v_message);
      error.name = 'TimeoutError';
      v_reject(error);
    }, v_limit_ms);
  });
  try {
    return await Promise.race([v_step, expired]);
  } finally {
    window.clearTimeout(timer);
  }
}

// One activation step: time limit, plus a record of how it ended.
async function runStep(v_name, v_step, v_limit_ms, v_message) {
  const started = Date.now();
  traceStep(v_name, 'started');
  try {
    const result = await withTimeLimit(v_step, v_limit_ms, v_message);
    traceStep(v_name, `done in ${Date.now() - started} ms`);
    return result;
  } catch (v_error) {
    traceStep(v_name, `failed after ${Date.now() - started} ms: ${v_error.name}: ${v_error.message}`);
    throw v_error;
  }
}

export function isAppleDevice() {
  return /iPhone|iPad|iPod/.test(navigator.userAgent)
    || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
}

export function isSamsungBrowser() {
  return /SamsungBrowser\//.test(navigator.userAgent);
}

export function motivIndisponibil(v_cheie) {
  if (!v_cheie) return 'Notificările nu sunt configurate pe server.';
  if (!('serviceWorker' in navigator) || !('PushManager' in window) || !('Notification' in window)) {
    return isAppleDevice()
      ? 'Pe iPhone, deschide aplicația de pe ecranul principal. Notificările cer un browser compatibil.'
      : 'Acest browser nu poate primi notificări. Deschide KBOT Mobil direct în Chrome.';
  }
  if (Notification.permission === 'denied') return 'Permite notificările din setările telefonului sau ale browserului.';
  return '';
}

export function inregistreazaWorker() {
  return navigator.serviceWorker.register(`${CALE}service-worker.js`, { scope: CALE, updateViaCache: 'none' });
}

async function readSubscription() {
  const inregistrare = await navigator.serviceWorker.getRegistration(CALE);
  return inregistrare ? inregistrare.pushManager.getSubscription() : null;
}

export async function abonamentLocal() {
  if (!('serviceWorker' in navigator) || !('PushManager' in window)) return null;
  return withTimeLimit(readSubscription(), STEP_LIMIT_MS,
    'Telefonul nu a răspuns la citirea abonamentului de notificări. Închide aplicația de tot și deschide-o din nou.');
}

async function startWorker() {
  await inregistreazaWorker();
  return navigator.serviceWorker.ready;
}

async function subscribeDevice(v_registration, v_key) {
  let abonament = await v_registration.pushManager.getSubscription();
  if (abonament?.options.applicationServerKey) {
    const anterior = new Uint8Array(abonament.options.applicationServerKey);
    // A subscription made with another server key cannot be reused.
    if (anterior.length !== v_key.length || !anterior.every((v_octet, v_index) => v_octet === v_key[v_index])) {
      await eliminaLocal(abonament);
      abonament = null;
    }
  }
  abonament ??= await v_registration.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: v_key });
  return abonament;
}

// True: the permission is given. False: the phone gave no answer, so the
// subscription is tried anyway. A refusal throws.
async function askPermission() {
  let answer;
  try {
    // Called before any await: some browsers ask only inside the user's tap.
    answer = await runStep('permission', Notification.requestPermission(), PERMISSION_LIMIT_MS, 'no answer');
  } catch (v_error) {
    if (v_error.name !== 'TimeoutError') throw v_error;
  }
  const state = Notification.permission;
  traceStep('permission', `answer=${answer ?? 'none'}, state=${state}`);
  if (answer === 'granted' || state === 'granted') return true;
  if (answer !== undefined || state === 'denied') throw new Error('Permisiunea pentru notificări nu a fost acordată.');
  return false;
}

export async function activeazaPush(v_cheie, v_cerere) {
  activationTrace = [];
  traceStep('start', `permission=${Notification.permission}`);
  // A permission already given is not asked again: on some phones the request never answers.
  const unanswered = Notification.permission !== 'granted' && !await askPermission();
  const inregistrare = await runStep('service-worker', startWorker(), STEP_LIMIT_MS,
    'Activarea s-a oprit la pornirea serviciului de notificări. Închide aplicația de tot, deschide-o din nou și încearcă iar.');
  let abonament;
  try {
    abonament = await runStep('subscribe', subscribeDevice(inregistrare, dinBase64url(v_cheie)), STEP_LIMIT_MS,
      'Activarea s-a oprit la abonarea telefonului. Verifică legătura la internet și încearcă din nou.');
  } catch (v_error) {
    if (!unanswered) throw v_error;
    throw new Error('Activarea s-a oprit la permisiune: telefonul nu a răspuns, iar abonarea nu a reușit '
      + `(permisiune citită: ${Notification.permission}).`, { cause: v_error });
  }
  try {
    await v_cerere('push/activeaza', abonament.toJSON());
  } catch (v_error) {
    traceStep('server', `failed: ${v_error.name}: ${v_error.message}`);
    throw v_error;
  }
  traceStep('server', 'saved');
}

export async function dezactiveazaPush(v_cerere) {
  const abonament = await abonamentLocal();
  await v_cerere('push/dezactiveaza', { endpoint: abonament?.endpoint ?? null });
  await eliminaLocal(abonament);
}

export async function eliminaLocal(v_abonament) {
  if (!v_abonament) return;
  const removed = await withTimeLimit(v_abonament.unsubscribe(), STEP_LIMIT_MS,
    'Telefonul nu a răspuns la oprirea abonamentului de notificări. Închide aplicația de tot și deschide-o din nou.');
  if (!removed) throw new Error('Browserul nu a confirmat dezactivarea abonamentului local.');
}
