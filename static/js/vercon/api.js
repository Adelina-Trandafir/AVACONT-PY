// slice VC01-02/03: the one fetch wrapper of the VERCON page. Adds the portal token, the unit and a request id
// (echoed by the server in logs and shown in the error box) and aborts on cleanup.
import { beginSessionExit } from '../utils/session-exit.js';
import { isSessionReconnectConfigured, sessionLost, SESSION_RESUMED_REASON, RESUMED_MESSAGE, waitForReconnect } from '../utils/session-reconnect.js';
const PORTAL_TOKEN_KEY = 'kbot-portal-token';

export function portalToken() {
  try { return window.sessionStorage.getItem(PORTAL_TOKEN_KEY) || ''; } catch (k_error) { console.error('[vercon] sessionStorage is blocked', k_error); return ''; }
}

export function toPortal(k_dropToken) {
  if (k_dropToken) {
    beginSessionExit();
    try { window.sessionStorage.removeItem(PORTAL_TOKEN_KEY); } catch (k_error) { console.error('[vercon] sessionStorage is blocked', k_error); }
  }
  window.location.replace('/portal?next=' + encodeURIComponent('/vercon'));
}

function requestId() {
  return globalThis.crypto?.randomUUID?.().replaceAll('-', '') || `${Date.now()}${Math.random().toString(16).slice(2)}`;
}

// One signal that aborts when any of the given ones does. AbortSignal.any is missing in browsers older than
// Chrome 116 / Firefox 124 / Safari 17.4 («AbortSignal.any is not a function»), so fall back to a linked controller.
export function anySignal(k_signals) {
  if (typeof AbortSignal.any === 'function') return AbortSignal.any(k_signals);
  const k_controller = new AbortController();
  for (const k_item of k_signals) {
    if (k_item.aborted) { k_controller.abort(k_item.reason); break; }
    k_item.addEventListener('abort', () => k_controller.abort(k_item.reason), { once: true, signal: k_controller.signal });
  }
  return k_controller.signal;
}

// slice VC04-08: a 401 on a work request opens the ONE reconnect dialog and waits for it. A read (GET) is then repeated once with the
// new token; anything else is NOT sent again: the operator repeats it by hand, after looking at what is on screen.
export { SESSION_RESUMED_REASON, RESUMED_MESSAGE, waitForReconnect };

export function createApi({ getUnit, signal, extraHeaders = () => ({}) }) {
  return async function api(k_path, k_options = {}, k_retried = false) {
    const k_id = requestId();
    const k_headers = { Accept: 'application/json', 'X-Portal-Token': portalToken(), 'X-Request-Id': k_id, ...(getUnit() ? { 'X-Vercon-Unit': getUnit() } : {}), ...extraHeaders(), ...(k_options.headers || {}) };
    const k_signal = signal && k_options.signal ? anySignal([signal, k_options.signal]) : k_options.signal || signal;
    const k_response = await fetch(k_path, { ...k_options, headers: k_headers, signal: k_signal });
    const k_binary = k_options.responseType === 'arrayBuffer';
    const k_result = k_response.ok && k_binary ? null : await k_response.json().catch(() => ({}));
    if (k_response.status === 401 && isSessionReconnectConfigured()) {
      const k_back = await sessionLost();
      if (k_back && !k_retried && (!k_options.method || k_options.method === 'GET') && !k_options.body) return api(k_path, k_options, true);
      throw k_back
        ? Object.assign(new Error(RESUMED_MESSAGE), { reason: SESSION_RESUMED_REASON, status: 401, requestId: k_id })
        : Object.assign(new DOMException(k_result?.error || 'Autentificați-vă.', 'AbortError'), { status: 401, reason: k_result?.reason, requestId: k_id });
    }
    if (k_response.status === 401 || k_result?.reason === 'UNITATE_NEDESCHISA') {
      toPortal(k_response.status === 401);
      // Navigation has begun; callers must stop without painting another operation error.
      throw Object.assign(new DOMException(k_result?.error || 'Autentificați-vă.', 'AbortError'), {
        status: k_response.status, reason: k_result?.reason, requestId: k_response.headers.get('X-Request-Id') || k_id,
      });
    }
    if (!k_response.ok) throw Object.assign(new Error(k_result.error || `Eroare HTTP ${k_response.status}`), { reason: k_result.reason, status: k_response.status, fields: k_result.fields || null, requestId: k_response.headers.get('X-Request-Id') || k_id });
    return k_binary ? k_response.arrayBuffer() : k_result;
  };
}
