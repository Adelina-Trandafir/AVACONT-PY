// What the phone can tell about itself, for the report sent to the server (SLICE-MB01-12).
// It only reads: it asks for no permission and changes no subscription.
import { dinBase64url } from './passkey.js';
import { readActivationTrace } from './push-client.js';

const SCOPE = '/kbot-mobil/';
const PROBE_LIMIT_MS = 5000;

// A reading that fails or never answers is itself a finding: it goes into the report.
async function probe(v_read) {
  let timer;
  const expired = new Promise(v_resolve => {
    timer = window.setTimeout(() => v_resolve(`no answer in ${PROBE_LIMIT_MS} ms`), PROBE_LIMIT_MS);
  });
  try {
    return await Promise.race([(async () => v_read())(), expired]);
  } catch (v_error) {
    return `error ${v_error.name}: ${v_error.message}`;
  } finally {
    window.clearTimeout(timer);
  }
}

async function readPermission(v_query) {
  return (await navigator.permissions.query(v_query)).state;
}

async function readWorkers() {
  const registrations = await navigator.serviceWorker.getRegistrations();
  return registrations.map(v_item => ({
    scope: v_item.scope,
    active: v_item.active?.state ?? null,
    waiting: v_item.waiting?.state ?? null,
    installing: v_item.installing?.state ?? null,
  }));
}

async function readPushPermission() {
  const registration = await navigator.serviceWorker.getRegistration(SCOPE);
  return registration ? registration.pushManager.permissionState({ userVisibleOnly: true }) : 'no service worker';
}

async function readSubscription(v_server_key) {
  const registration = await navigator.serviceWorker.getRegistration(SCOPE);
  const subscription = await registration?.pushManager.getSubscription();
  if (!subscription) return 'none';
  const used = subscription.options.applicationServerKey;
  const wanted = v_server_key ? dinBase64url(v_server_key) : null;
  // Only the push service's host: the full address is the key to this phone.
  return {
    service: new URL(subscription.endpoint).host,
    same_server_key: used && wanted
      ? new Uint8Array(used).join() === wanted.join()
      : 'unknown',
  };
}

export async function dateTelefon(v_server_key) {
  const readers = {
    taken_at: () => new Date().toISOString(),
    timezone: () => Intl.DateTimeFormat().resolvedOptions().timeZone,
    user_agent: () => navigator.userAgent,
    // The user agent text hides the phone model and the Android version; this does not.
    device: () => navigator.userAgentData
      ? navigator.userAgentData.getHighEntropyValues(['model', 'platformVersion', 'fullVersionList'])
      : 'not available',
    language: () => navigator.language,
    online: () => navigator.onLine,
    secure_context: () => window.isSecureContext,
    display_mode: () => ['standalone', 'minimal-ui', 'fullscreen', 'browser']
      .find(v_mode => window.matchMedia(`(display-mode: ${v_mode})`).matches) ?? 'unknown',
    screen: () => `${window.screen.width}x${window.screen.height} @${window.devicePixelRatio}`,
    notification_permission: () => window.Notification?.permission ?? 'not available',
    permissions_notifications: () => readPermission({ name: 'notifications' }),
    permissions_push: () => readPermission({ name: 'push', userVisibleOnly: true }),
    push_manager: () => 'PushManager' in window,
    push_permission_state: readPushPermission,
    service_workers: readWorkers,
    service_worker_controls_page: () => Boolean(navigator.serviceWorker.controller),
    subscription: () => readSubscription(v_server_key),
    last_activation: readActivationTrace,
  };
  const entries = await Promise.all(Object.entries(readers)
    .map(async ([v_name, v_read]) => [v_name, await probe(v_read)]));
  return Object.fromEntries(entries);
}
