# utils/journal_ops.py
"""
The operation journal of slice JRN1-02 (plan: docs/PLANS/PLAN_JRN0_JURNAL_OPERATII.md, stage 2).

Every request that writes (POST / PUT / PATCH / DELETE) gets one row in AVACONT_JURNAL.JRN_Operations
(sql/JRN1_02_jurnal_operatii.sql):

    before_request    a new OpKey, the row inserted at once: route, path, IP, application, what was sent
    after_request     the status and, on a refusal, the «error» field the client reads
    teardown_request  the row completed: end, duration, user, database, machine, status, the exception if any

The row is written when the request STARTS, so a request that dies half way stays visible, without an end.
Failures are included. The connections the request opens get @jrn_op / @jrn_user (tag_connection, called by
utils/database.py), so the rows the trg_jrn_ triggers write (JRN1-01) point back to this operation.

Left out on purpose:
  - the old Access/VBA client (X-Api-Key): its server is not journaled;
  - POST /api/vizita: a page view of the public site, not a write of data.

What was sent is kept without secrets and files: the body of the sign-in, password, token, certificate and
registration routes is not kept at all; a key that names a password / token / secret has its value removed;
uploaded files and long base64 strings become «[fisier omis]»; the whole text is cut at 256 KB.

Best effort, like every audit write: a failure is logged and never reaches the caller.
"""
import json
import logging
import re
import time
import uuid

import mysql.connector
from flask import g, has_request_context, request

logger = logging.getLogger(__name__)

JOURNAL_DB = "AVACONT_JURNAL"
WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
BODY_MAX = 256 * 1024
FILE_TEXT_MIN = 2000

_SKIP_PATHS = {"/api/vizita"}
_NO_BODY = re.compile(r"/(auth|login|logout|password|parola|token|get_ef_token|certificat|inregistrare|coduri)(/|$)", re.IGNORECASE)
_SECRET_KEY = re.compile(r"pass|parol|token|secret|otp|apikey|api_key|private|privat|authorization", re.IGNORECASE)
_BASE64 = re.compile(r"^[A-Za-z0-9+/=\s]+$")
_ABOVE_BMP = re.compile("[\U00010000-\U0010FFFF]")    # utf8mb3 holds no 4-byte characters
_APPS = {"forexe": "KBOT", "efactura": "EFACTURA", "vercon": "VERCON", "avacont": "AVACONT", "adechit": "ADECHIT",
         "portal": "PORTAL", "chat": "CHAT", "auth": "KBOT"}


def init_app(app):
    app.before_request(_start)
    app.after_request(_answer)
    app.teardown_request(_end)


# ---------------------------------------------------------------------------
# Who, for the rows of the triggers
# ---------------------------------------------------------------------------
def _who():
    """(user, database, machine) of the request, from an authenticated KBOT context."""
    session = getattr(g, "session", None)
    if session is not None:
        return session.username, session.db_name, (getattr(session, "pcname", "") or None)
    portal = getattr(g, "portal", None)
    if portal:
        return portal.get("email"), portal.get("db_name"), None
    mobil = getattr(g, "mobil", None)
    if mobil:
        return mobil.get("cont"), None, None
    return None, None, None


def tag_connection(conn):
    """@jrn_op / @jrn_user on a connection opened inside a journaled request; nothing outside one."""
    try:
        if not has_request_context():
            return
        op = getattr(g, "jrn_op", None)
        if not op:
            return
        cur = conn.cursor()
        try:
            cur.execute("SET @jrn_op = %s, @jrn_user = %s", (op, _clean(_who()[0])))
        finally:
            cur.close()
    except Exception:      # noqa: BLE001  the journal must never break a connection
        logger.exception("[jrn] could not tag the connection")


# ---------------------------------------------------------------------------
# What was sent
# ---------------------------------------------------------------------------
def _clean(text):
    return None if text is None else _ABOVE_BMP.sub("?", str(text))


def _scrub(value, key=""):
    if isinstance(value, dict):
        return {k: _scrub(v, str(k)) for k, v in value.items()}
    if isinstance(value, list):
        return [_scrub(v, key) for v in value]
    if key and _SECRET_KEY.search(key) and value not in (None, ""):
        return "[omis]"
    if isinstance(value, str) and len(value) >= FILE_TEXT_MIN and (value.startswith("data:") or _BASE64.match(value)):
        return "[fisier omis, %d caractere]" % len(value)
    return value


def _body():
    if request.path.startswith("/api/kbot-mobil/"):
        return "[corp omis: autentificare sau abonament mobil]"
    if _NO_BODY.search(request.path):
        return "[corp omis: autentificare]"
    if request.mimetype == "multipart/form-data":
        sent = {k: (v if len(v) > 1 else v[0]) for k, v in request.form.to_dict(flat=False).items()}
        sent = _scrub(sent)
        files = [f.filename or k for k, f in request.files.items(multi=True)]
        if files:
            sent["_fisiere"] = ["[fisier omis: %s]" % name for name in files]
        text = json.dumps(sent, ensure_ascii=False, default=str)
    elif request.mimetype == "application/x-www-form-urlencoded":
        sent = {k: (v if len(v) > 1 else v[0]) for k, v in request.form.to_dict(flat=False).items()}
        text = json.dumps(_scrub(sent), ensure_ascii=False, default=str)
    else:
        raw = request.get_data(cache=True)            # cached: the view still reads the same body
        if not raw:
            return None
        try:
            text = json.dumps(_scrub(json.loads(raw)), ensure_ascii=False, default=str)
        except ValueError:
            text = raw.decode("utf-8", errors="replace")
            if len(text) >= FILE_TEXT_MIN and _BASE64.match(text):
                text = "[fisier omis, %d caractere]" % len(text)
    if len(text) > BODY_MAX:
        text = text[:BODY_MAX] + " [taiat la 256 KB]"
    return _clean(text)


def _app_name(path):
    parts = path.split("/")
    if len(parts) > 2 and parts[1] == "api":
        return _APPS.get(parts[2].lower(), parts[2].upper()[:32])
    return "WEB"


# ---------------------------------------------------------------------------
# The three hooks
# ---------------------------------------------------------------------------
# Database / table / right missing: the SQL files of JRN1-01/02 were not run yet. Said ONCE per process, not on every request.
_MISSING_ERRNOS = {1044, 1049, 1142, 1146}
_missing_said = False


def _warn_missing(err):
    global _missing_said
    if not _missing_said:
        _missing_said = True
        logger.warning("[jrn] the operation journal is off: %s (run sql/JRN1_01_jurnal_randuri.sql and sql/JRN1_02_jurnal_operatii.sql)", err)


def _journaled():
    if request.method not in WRITE_METHODS or request.path in _SKIP_PATHS:
        return False
    from utils.logger import is_legacy_request
    return not is_legacy_request()


def _start():
    conn = None
    try:
        if not _journaled():
            return
        from utils.database import get_kbot_connection
        conn = get_kbot_connection(JOURNAL_DB)      # opened before g.jrn_op exists, so it is not tagged
        conn.autocommit = True
        op = uuid.uuid4().hex
        rule = request.url_rule.rule if request.url_rule is not None else None
        cur = conn.cursor()
        try:
            cur.execute(
                "INSERT INTO JRN_Operations (OpKey, StartedAt, Ip, AppName, Method, Route, Path, RequestBody, RequestId) "
                "VALUES (%s, UTC_TIMESTAMP(3), %s, %s, %s, %s, %s, %s, %s)",
                (op, request.remote_addr, _app_name(request.path), request.method, _clean(rule),
                 _clean(request.path[:500]), _body(), _clean((request.headers.get("X-Request-Id") or "")[:64]) or None))
        finally:
            cur.close()
        g.jrn_op = op
        g.jrn_t0 = time.perf_counter()
        g.jrn_conn = conn
        conn = None
    except mysql.connector.Error as err:
        if getattr(err, "errno", None) in _MISSING_ERRNOS:
            _warn_missing(err)
        else:
            logger.exception("[jrn] operation start not journaled: %s %s", request.method, request.path)
    except Exception:      # noqa: BLE001
        logger.exception("[jrn] operation start not journaled: %s %s", request.method, request.path)
    finally:
        if conn is not None:
            try:
                conn.close()
            except mysql.connector.Error:
                logger.exception("[jrn] close after a failed start")


def _answer(response):
    try:
        if getattr(g, "jrn_conn", None) is not None:
            g.jrn_status = response.status_code
            if response.status_code >= 400 and response.is_json and not response.direct_passthrough:
                data = response.get_json(silent=True)
                if isinstance(data, dict) and data.get("error"):
                    g.jrn_error = str(data.get("error"))
    except Exception:      # noqa: BLE001
        logger.exception("[jrn] could not read the answer")
    return response


def _end(exc):
    conn = getattr(g, "jrn_conn", None)
    if conn is None:
        return
    g.jrn_conn = None
    try:
        user, db, machine = _who()
        status = getattr(g, "jrn_status", None) or (500 if exc is not None else None)
        error = getattr(g, "jrn_error", None)
        if exc is not None:
            error = ((error + " | ") if error else "") + "%s: %s" % (type(exc).__name__, exc)
        cur = conn.cursor()
        try:
            cur.execute(
                "UPDATE JRN_Operations SET EndedAt = UTC_TIMESTAMP(3), DurationMs = %s, UserName = %s, DbName = %s, "
                "MachineName = %s, StatusCode = %s, ErrorText = %s WHERE OpKey = %s",
                (int((time.perf_counter() - g.jrn_t0) * 1000.0), _clean(user), _clean(db), _clean(machine), status,
                 _clean(error[:4000]) if error else None, g.jrn_op))
        finally:
            cur.close()
    except Exception:      # noqa: BLE001
        logger.exception("[jrn] operation end not journaled: %s", getattr(g, "jrn_op", "?"))
    finally:
        try:
            conn.close()
        except mysql.connector.Error:
            logger.exception("[jrn] close at the end")
