// slice VC04-04: the page side of the exclusive access. One token per browser tab. It is taken when a form that works
// on data is opened, renewed by ONE interval (a third of the server's ttl), released when the form closes or the page
// is left, and every request carries it (X-Vercon-Lock, added in api.js). If the server says the token is gone
// (expired or taken over) the page is told once and the edited data stays on screen.
// slice VC04-08: while the reconnect dialog is open the interval is off. After the sign-in the reservation is checked for the
// same subunit and gestiune and taken again if it ran out; when another holder has the gestiune meanwhile, the data stays,
// the saves stay refused by the server, and the page keeps asking quietly until the gestiune is free (never a takeover).
import { portalToken, SESSION_RESUMED_REASON } from './api.js';
import { SESSION_LOST, SESSION_RESUMED } from '../utils/session-reconnect.js';

export function createLock({ api, signal, getUnit, onLost, onRegained = () => {}, onBlocked = onLost }) {
  let k_token = null;
  let k_timer = null;
  let k_retry = null;
  let k_ttl = 0;
  let k_scope = null;   // { subunit, gestiune } the token belongs to (or the one being won back after a reconnect)

  const k_stop = () => { if (k_timer) { clearInterval(k_timer); k_timer = null; } };
  const k_stopRetry = () => { if (k_retry) { clearInterval(k_retry); k_retry = null; } };
  const k_every = () => Math.max(5000, (k_ttl * 1000) / 3);
  const k_json = (k_body) => ({ method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(k_body) });

  async function k_beat() {
    try { await api('/api/vercon/lock/heartbeat', k_json(k_scope)); }
    catch (k_error) {
      if (k_error.name === 'AbortError' || k_error.reason === SESSION_RESUMED_REASON) return;   // the reconnect decides
      if (k_error.reason === 'LOCK_LOST') { k_stop(); k_token = null; k_scope = null; onLost(k_error.message); }
      else console.error('[vercon] heartbeat failed', k_error);   // a network blip: the next beat decides
    }
  }

  // Takes the gestiune again without taking it OVER from anybody. true when this tab holds it afterwards.
  async function k_regain(k_first) {
    if (!k_scope || k_token) return Boolean(k_token);
    try {
      const k_result = await api('/api/vercon/lock/acquire', k_json({ ...k_scope, takeover: false }));
      const k_waited = k_retry !== null;   // won after some quiet retries: say so
      k_token = k_result.token; k_ttl = k_result.ttl; k_stopRetry();
      k_timer = setInterval(k_beat, k_every());
      if (k_waited) onRegained();
      return true;
    } catch (k_error) {
      if (k_error.name === 'AbortError' || k_error.reason === SESSION_RESUMED_REASON) return false;
      if (k_first && k_error.reason === 'GESTIUNE_OCCUPIED') onBlocked(`${k_error.message} Datele dvs. au rămas în formular; salvarea este posibilă după ce gestiunea se eliberează.`);
      else if (k_first) console.error('[vercon] the reservation could not be taken again', k_error);
      if (!k_retry) k_retry = setInterval(() => { void k_regain(false); }, k_every());
      return false;
    }
  }

  // After a reconnect: is the reservation still ours? If not, win it back (a different holder keeps it).
  async function k_resume() {
    if (!k_scope) return;
    if (k_token) {
      try {
        await api('/api/vercon/lock/heartbeat', k_json(k_scope));
        k_timer = setInterval(k_beat, k_every());
        return;
      } catch (k_error) {
        if (k_error.name === 'AbortError') return;
        if (k_error.reason !== 'LOCK_LOST') { console.error('[vercon] reservation check failed', k_error); k_timer = setInterval(k_beat, k_every()); return; }
        k_token = null;
      }
    }
    await k_regain(true);
  }

  window.addEventListener(SESSION_LOST, () => { k_stop(); k_stopRetry(); }, { signal });
  window.addEventListener(SESSION_RESUMED, () => { void k_resume(); }, { signal });

  return {
    get token() { return k_token; },
    get held() { return k_token !== null; },
    holds: (k_selection) => k_token !== null && k_scope.subunit === k_selection.subunit && k_scope.gestiune === k_selection.gestiune,
    // takeover: true only after the operator confirmed taking the gestiune over from another tab of theirs
    async acquire(k_selection, k_takeover = false) {
      await this.release();
      const k_body = { subunit: k_selection.subunit, gestiune: k_selection.gestiune, takeover: k_takeover };
      const k_result = await api('/api/vercon/lock/acquire', k_json(k_body));
      k_token = k_result.token; k_ttl = k_result.ttl; k_scope = { subunit: k_selection.subunit, gestiune: k_selection.gestiune };
      k_timer = setInterval(k_beat, k_every());
    },
    async release(k_keepalive = false) {
      k_stopRetry();
      if (!k_token) { k_scope = null; return; }
      const k_old = k_token; const k_oldScope = k_scope;
      k_stop(); k_token = null; k_scope = null;
      try {
        await fetch('/api/vercon/lock/release', { method: 'POST', keepalive: k_keepalive, signal: k_keepalive ? undefined : signal,
          headers: { 'Content-Type': 'application/json', 'X-Portal-Token': portalToken(), 'X-Vercon-Unit': getUnit(), 'X-Vercon-Lock': k_old },
          body: JSON.stringify(k_oldScope) });
      } catch (k_error) { if (k_error.name !== 'AbortError') console.error('[vercon] release failed', k_error); }
    },
  };
}
