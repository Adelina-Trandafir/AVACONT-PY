// The server owns the deadline. Page load and the operator's activity (typing, clicks, scrolling, touch --
// never mouse movement) renew it; polling only reads it.
import { messageBox } from '../utils/confirm-box.js';
import { beginSessionExit } from '../utils/session-exit.js';
import { SESSION_LOST, SESSION_RESUMED } from '../utils/session-reconnect.js';

const RESYNC_MS = 60 * 1000;
// Scrolling (wheel, scroll, touch-drag) is deliberately not activity: only someone who scrolls and does nothing else is logged out.
const ACTIVITY_EVENTS = ['keydown', 'input', 'pointerdown', 'click'];
const ACTIVITY_SEND_MS = 20 * 1000;   // at most one renewal call per 20 s of continuous activity
const clock = seconds => `${String(Math.floor(seconds / 60)).padStart(2, '0')}:${String(seconds % 60).padStart(2, '0')}`;

async function readSession(token, signal, renew = false) {
  const response = await fetch(`/api/portal/session/${renew ? 'renew' : 'check'}`, {
    method: renew ? 'POST' : 'GET', headers: { 'X-Portal-Token': token() }, cache: 'no-store', signal,
  });
  if (response.status === 401) return { expires_in: 0 };
  if (!response.ok) throw new Error(`Eroare HTTP ${response.status}`);
  return response.json();
}

// Injectable thresholds/checkSession are used only by the isolated local demo.
// recover (slice VC04-08): when given, an expired session does NOT end the page: the timer pauses (no polling, no listeners, no
// notice), recover() reconnects the operator, and ONE fresh run starts when the page announces SESSION_RESUMED.
// Without it the old terminal exit stays.
export function startSessionTimer({ token, onExpired, host, warningSeconds = 15 * 60, criticalSeconds = 5 * 60,
  showFromSeconds = warningSeconds, checkSession, renewSession, recover }) {
  const check = checkSession || (signal => readSession(token, signal));
  // A demo supplying its own clock stays isolated from authenticated session routes.
  const renew = renewSession || checkSession || (signal => readSession(token, signal, true));
  let deadline = 0, stopped = false, paused = true, left = false, syncing = false, warned = 0, notice = null, noticeLevel = 0;
  let total = 0, lastSent = 0, sending = false, run = 0;
  let abort = new AbortController(), tick, sync;
  const header = host?.closest('header');
  const closeNotice = () => { notice?.close(); notice = null; };
  // Stops the polling, the clock and the activity listeners of the current run; the page-level listeners stay.
  const pause = () => {
    if (paused) return;
    paused = true; abort.abort(); clearInterval(tick); clearInterval(sync);
    document.removeEventListener('visibilitychange', wake);
    ACTIVITY_EVENTS.forEach(name => document.removeEventListener(name, active, true));
    closeNotice(); header?.classList.remove('is-session-ending');
    if (host) host.hidden = true;
  };
  const stop = () => {
    if (stopped) return;
    stopped = true; pause();
    window.removeEventListener('pagehide', stop);
    window.removeEventListener('app:session-expired', stop);
    window.removeEventListener(SESSION_LOST, pause);
    window.removeEventListener(SESSION_RESUMED, begin);
  };
  const leave = () => {
    if (left || stopped || paused) return;
    if (recover) {
      pause();   // the dialog's own SESSION_LOST finds the timer already quiet
      void Promise.resolve(recover()).then(back => { if (!back && !stopped && !left) { left = true; stop(); beginSessionExit(); onExpired(); } })
        .catch(error => console.error('[session] Reconectarea a eșuat', error));
      return;
    }
    left = true; stop(); beginSessionExit(); onExpired();
  };
  const noticeText = seconds => recover
    ? (noticeLevel === 2
      ? `Deconectare automată în ${clock(seconds)}.\nSalvați acum și încheiați lucrul. La expirare vi se cere să vă autentificați din nou; formularele și datele introduse rămân în pagină, dar nu se pot salva până la reconectare.`
      : `Mai sunt ${Math.ceil(seconds / 60)} minute până la deconectare (${clock(seconds)}).\nApropiați-vă de încheierea lucrării și salvați modificările. La expirare vi se va cere să vă autentificați din nou, fără să pierdeți datele din pagină.`)
    : (noticeLevel === 2
      ? `Deconectare automată în ${clock(seconds)}.\nSalvați acum și încheiați lucrul. La expirare toate ferestrele și formularele se închid fără confirmare. Modificările nesalvate se pierd.`
      : `Mai sunt ${Math.ceil(seconds / 60)} minute până la deconectare (${clock(seconds)}).\nApropiați-vă de încheierea lucrării și salvați modificările. Sesiunea se va închide automat la expirarea timpului.`);
  const show = seconds => {
    if (host) {
      host.hidden = seconds > showFromSeconds;
      const value = host.querySelector('b'); if (value) value.textContent = clock(seconds);
      host.classList.toggle('is-urgent', seconds <= criticalSeconds);
      host.title = 'Timp rămas până la deconectarea automată. Orice activitate (tastare, click, salvare, ștergere) îl reia de la capăt.';
    }
    header?.classList.toggle('is-session-ending', seconds <= criticalSeconds);
    const level = seconds <= criticalSeconds ? 2 : seconds <= warningSeconds ? 1 : 0;
    if (level < warned) { warned = level; closeNotice(); }
    if (level > warned) {
      warned = level; closeNotice(); noticeLevel = level;
      const box = messageBox(noticeText(seconds), {
        title: level === 2 ? 'Deconectare iminentă — salvați acum' : 'Sesiunea se apropie de încheiere', warning: level === 2,
      });
      notice = box;
      box.closed.then(() => { if (notice === box) notice = null; });
    }
    notice?.setText(noticeText(seconds));
  };
  const runTick = () => {
    if (!deadline || stopped || paused) return;
    const seconds = Math.max(0, Math.ceil((deadline - Date.now()) / 1000));
    // Another page sharing the token may have renewed it since the last poll.
    if (seconds === 0) { void resync(); return; }
    show(seconds);
  };
  const resync = async (initial = false) => {
    if (stopped || paused || syncing) return;
    syncing = true;
    const mine = run, started = Date.now();
    try {
      const data = await (initial ? renew : check)(abort.signal);
      if (stopped || paused || mine !== run) return;
      if (data.authenticated === false || Number.isFinite(data.expires_in) && data.expires_in <= 0) { leave(); return; }
      if (Number.isFinite(data.expires_in)) {
        deadline = started + Math.max(0, data.expires_in) * 1000;
        if (initial || !total) total = data.expires_in;
      }
      runTick();
    } catch (error) {
      if (error.name !== 'AbortError' && mine === run) {
        console.error('[session] Timpul sesiunii nu a putut fi citit', error);
        if (deadline && deadline <= Date.now()) leave();
      }
    }
    finally { if (mine === run) syncing = false; }
  };
  // Activity: the count starts over at once on the page; the server is told at most every ACTIVITY_SEND_MS.
  function active(event) {
    if (event.type === 'pointerdown' && event.pointerType === 'touch') return;   // a finger down may be the start of a scroll; the tap's own click counts
    if (stopped || paused || !deadline || !total) return;
    const now = Date.now();
    if (deadline <= now) return;   // already over: only the server may say whether it really is
    deadline = now + total * 1000;
    runTick();
    if (sending || now - lastSent < ACTIVITY_SEND_MS) return;
    sending = true; lastSent = now;
    const mine = run;
    renew(abort.signal)
      .then(data => {
        if (stopped || paused || mine !== run) return;
        if (data.authenticated === false || Number.isFinite(data.expires_in) && data.expires_in <= 0) leave();
      })
      .catch(error => { if (error.name !== 'AbortError') console.error('[session] Activitatea nu a putut fi trimisă', error); })
      .finally(() => { if (mine === run) sending = false; });
  }
  function wake() { if (!document.hidden) { runTick(); if (!stopped && !paused) void resync(); } }
  // One run = one clock, one poll, one set of activity listeners. A new run forgets the old one completely.
  function begin() {
    if (stopped || !paused) return;
    paused = false; run += 1; abort = new AbortController();
    deadline = 0; total = 0; lastSent = 0; sending = false; syncing = false; warned = 0; noticeLevel = 0; left = false;
    tick = setInterval(runTick, 1000); sync = setInterval(resync, RESYNC_MS);
    document.addEventListener('visibilitychange', wake);
    ACTIVITY_EVENTS.forEach(name => document.addEventListener(name, active, { capture: true, passive: true }));
    void resync(true);
  }
  window.addEventListener('pagehide', stop, { once: true });
  window.addEventListener('app:session-expired', stop, { once: true });
  if (recover) { window.addEventListener(SESSION_LOST, pause); window.addEventListener(SESSION_RESUMED, begin); }
  begin();
  return stop;
}
