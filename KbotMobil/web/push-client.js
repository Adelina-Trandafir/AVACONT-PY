import { dinBase64url } from './passkey.js';

const CALE = '/kbot-mobil/';

export function motivIndisponibil(v_cheie) {
  if (!v_cheie) return 'Notificările nu sunt configurate pe server.';
  if (!('serviceWorker' in navigator) || !('PushManager' in window) || !('Notification' in window)) {
    return 'Pe iPhone, deschide aplicația de pe ecranul principal. Notificările cer un browser compatibil.';
  }
  if (Notification.permission === 'denied') return 'Permite notificările din setările telefonului sau ale browserului.';
  return '';
}

export function inregistreazaWorker() {
  return navigator.serviceWorker.register(`${CALE}service-worker.js`, { scope: CALE, updateViaCache: 'none' });
}

export async function abonamentLocal() {
  if (!('serviceWorker' in navigator) || !('PushManager' in window)) return null;
  const inregistrare = await navigator.serviceWorker.getRegistration(CALE);
  return inregistrare ? inregistrare.pushManager.getSubscription() : null;
}

export async function activeazaPush(v_cheie, v_cerere) {
  const permisiune = await Notification.requestPermission();
  if (permisiune !== 'granted') throw new Error('Permisiunea pentru notificări nu a fost acordată.');
  await inregistreazaWorker();
  const inregistrare = await navigator.serviceWorker.ready;
  const cheie = dinBase64url(v_cheie);
  let abonament = await inregistrare.pushManager.getSubscription();
  if (abonament?.options.applicationServerKey) {
    const anterior = new Uint8Array(abonament.options.applicationServerKey);
    if (anterior.length !== cheie.length || !anterior.every((v_octet, v_index) => v_octet === cheie[v_index])) {
      await eliminaLocal(abonament);
      abonament = null;
    }
  }
  abonament ??= await inregistrare.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: cheie });
  await v_cerere('push/activeaza', abonament.toJSON());
}

export async function dezactiveazaPush(v_cerere) {
  const abonament = await abonamentLocal();
  await v_cerere('push/dezactiveaza', { endpoint: abonament?.endpoint ?? null });
  await eliminaLocal(abonament);
}

export async function eliminaLocal(v_abonament) {
  if (v_abonament && !await v_abonament.unsubscribe()) {
    throw new Error('Browserul nu a confirmat dezactivarea abonamentului local.');
  }
}
