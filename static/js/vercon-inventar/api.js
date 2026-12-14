import { portalToken, waitForReconnect, RESUMED_MESSAGE, SESSION_RESUMED_REASON } from '../vercon/api.js';
import { state } from './state.js';
import { beginSessionExit } from '../utils/session-exit.js';
import { isSessionReconnectConfigured } from '../utils/session-reconnect.js';

export function login() { window.location.replace('/portal?next=' + encodeURIComponent('/vercon-inventar')); }
export function makeApi(signal, getLock) {
  return async function api(path, options = {}, retried = false) {
    const headers = { Accept: 'application/json', 'X-Portal-Token': portalToken(), 'X-Request-Id': crypto.randomUUID(),
      ...(state.unit ? { 'X-Vercon-Unit': state.unit } : {}),
      ...(state.ctx ? { 'X-Vercon-Version': state.ctx.version } : {}),
      ...(getLock()?.token ? { 'X-Vercon-Lock': getLock().token } : {}), ...options.headers };
    const response = await fetch(path, { ...options, headers, signal: options.signal || signal });
    const binary = options.responseType === 'arrayBuffer';
    const result = response.ok && binary ? null : await response.json().catch(() => ({}));
    // slice VC04-08: the reconnect dialog covers the page; a read is repeated once after it, a write is left for the operator to repeat
    if (response.status === 401 && isSessionReconnectConfigured()) {
      const back = await waitForReconnect(401);
      if (back && !retried && (!options.method || options.method === 'GET') && !options.body) return api(path, options, true);
      throw back ? Object.assign(new Error(RESUMED_MESSAGE), { reason: SESSION_RESUMED_REASON, status: 401 })
        : new DOMException('Autentificare necesară.', 'AbortError');
    }
    if (response.status === 401 || result?.reason === 'UNITATE_NEDESCHISA') { beginSessionExit(); login(); throw new DOMException('Autentificare necesară.', 'AbortError'); }
    if (!response.ok) {
      const detail = Object.values(result.fields || {}).join(' ');
      throw Object.assign(new Error((result.error || `Eroare HTTP ${response.status}`) + (detail ? ' ' + detail : '')),
        { status: response.status, reason: result.reason });
    }
    return binary ? response.arrayBuffer() : result;
  };
}
export function post(api, path, data) { return api(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data) }); }
