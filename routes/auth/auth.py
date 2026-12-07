# routes/auth.py
"""
K-BOT login / session endpoints.

EVERY connection in this module goes to the K-BOT server (DB_CONFIG_NEW), never
to the legacy one the Access/VBA clients still write to — login, the login tables
and the audit journal all live there. See utils/database.py for the split.

Model (option A):
  - Identity is proven by trying to log in to MariaDB AS the operator
    (username = e-mail, lowercase). If that login works, the person is real.
    The password is used ONLY for that check and is then thrown away — it is
    never stored in the session.
  - Which databases a person may open, their role, and their last SS come from
    three tables in AVACONT_COMUN, read through the service account
    (get_kbot_comun_connection). The read-only 'db_reader' account existed only
    on the legacy server and has no counterpart on the new one, so the reads use
    the same account as the writes. Operators never touch AVACONT_COMUN:
      * Unitati               (DC, NumeUnitate, CF)
      * Unitati_Utilizatori   (UN, DC, Rol, LastSS)
      * Unitati_Ani           (DC, AN, SS, CodProgram)
  - A successful login mints an opaque bearer token (a random string that stands
    in for "this person is logged in"), kept in routes.auth.session_store.STORE —
    the SAME registry the data-route guard validates against. The backend is either
    in-memory (single-worker Gunicorn, like _upload_sessions) or Redis (shared,
    multi-worker safe), chosen by SESSION_BACKEND in config.
  - Post-login endpoints authenticate with that token via guard.require_session,
    which exposes the live session as g.session — never with the password.
  - Business events are written to the Jurnal audit table, keyed by the acting
    user (UN). Only auth events are attributable here today; data-action logging
    arrives with token enforcement on the data endpoints.

Endpoints:
  POST /api/auth/units     (pre-auth)  -> databases this user may open (friendly names)
  POST /api/auth/login     (pre-auth)  -> token + identity + last SS
  POST /api/auth/logout    (token)     -> drop the session
  GET  /api/auth/my-units  (token)     -> units of the logged-in user (slice 0097)
  POST /api/auth/switch-unit (token)   -> open another unit of the same user (slice 0097)
  GET  /api/auth/periods   (token)     -> year / SS / CodProgram catalog for a database
  POST /api/auth/last-ss   (token)     -> remember the SS the user just picked
  POST /api/auth/password/code    (token) -> check the current password, e-mail a one-time code
  POST /api/auth/password/change  (token) -> current password + code + new password -> SET PASSWORD

Password change (slice 0072) -- two factors, one after the other:
  1. the current password, proven the same way login proves it (a MariaDB login AS the
     operator), and
  2. a 6-digit code sent to the operator's e-mail (the user name), kept as a session
     note (routes.auth.session_store) hashed, for _PWD_CODE_TTL seconds, at most
     _PWD_CODE_MAX_ATTEMPTS tries. The change itself is `SET PASSWORD` on the operator's
     OWN connection, so no privilege of the service account is involved. The legacy
     server gets the same change best-effort (same accounts on both machines), and the
     answer says whether it took.
"""
import hashlib
import hmac
import logging
import os
import secrets
import time
from datetime import datetime, timezone

import mysql.connector
from flask import Blueprint, request, jsonify, g

from utils.database import (get_kbot_connection, get_kbot_comun_connection,
                            kbot_server_address, legacy_server_address)
from routes.auth.session_store import STORE, REASON_CONTEXT_MISMATCH, SCOPE_FULL, SCOPE_PASSWORD_CHANGE
from routes.auth.guard import require_session, require_session_any_scope, json_response
from routes.auth import account_state, password_policy
from routes.auth.ratelimit import LIMITER
from routes.auth import mailer

auth_bp = Blueprint("auth", __name__)
logger = logging.getLogger(__name__)

# MySQL/MariaDB error number for "access denied" (wrong user or password).
_ER_ACCESS_DENIED = 1045

# Baza comuna care contine tabelele de login.
COMMON_DB = "AVACONT_COMUN"

# Mesaj (RO, diacritice literale) returnat cu 429 cand limita anti-forta-bruta
# blocheaza IP-ul sau perechea (IP, utilizator). Durata blocarii = _LOCKOUT din
# routes/auth/ratelimit.py (15 min).
_RATE_LIMIT_MSG = "Prea multe încercări eșuate. Reîncercați peste 15 minute."

# NOTA (fix split-brain): sesiunile traiesc ACUM intr-un singur registru,
# routes.auth.session_store.STORE — acelasi pe care il valideaza guard.require_session
# de pe rutele de date. Istoric, auth.py tinea un dict privat `_sessions` + propriul
# decorator, deci un token emis la login era INVIZIBIL rutelor de date (401 pe prima
# cerere autentificata). Un singur STORE = o singura sursa de adevar.


# ---------------------------------------------------------------------------
# Identity check (option A): can this e-mail + password log in to MariaDB?
# ---------------------------------------------------------------------------
def _verify_operator(username: str, password: str) -> bool:
    """
    True if (username, password) is a valid MariaDB login.
    Connects with NO default database (operator accounts are USAGE-only).
    The connection is opened only to prove the password, then closed at once.
    """
    host, port = kbot_server_address()
    conn = None
    try:
        conn = mysql.connector.connect(
            host=host,
            port=port,
            user=username,
            password=password,
            connection_timeout=10, time_zone="+00:00",
        )
        return True
    except mysql.connector.Error as err:
        if getattr(err, "errno", None) == _ER_ACCESS_DENIED:
            return False        # wrong user / password
        raise                   # server down / network — a real error, surface it
    finally:
        if conn is not None and conn.is_connected():
            conn.close()


# ---------------------------------------------------------------------------
# Audit log (business events). Best-effort: a failed log write must NEVER break
# the user's action — but it is recorded in the app log, not silently dropped.
# Written by the service account (INSERT on Jurnal); db_reader is read-only.
# ---------------------------------------------------------------------------
def _log_action(un, dc, actiune, tinta=None, detalii=None,
                rezultat="OK", masina=None, ip=None):
    conn = None
    try:
        conn = get_kbot_connection(COMMON_DB)   # contul de serviciu al serverului K-BOT
        cur = conn.cursor()
        cur.execute(
            """
            INSERT INTO Jurnal (Moment, UN, DC, Actiune, Tinta, Detalii, Rezultat, Masina, IP)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (datetime.now(timezone.utc), un, dc, actiune, tinta, detalii,
             rezultat, masina, ip),
        )
        conn.commit()
    except mysql.connector.Error as err:
        # Do not break the caller; surface the failure in the server log.
        logger.error("audit log write failed (%s / %s): %s", actiune, un, err)
        if conn is not None:
            try:
                conn.rollback()
            except mysql.connector.Error:
                pass
    finally:
        if conn is not None and conn.is_connected():
            conn.close()


# Public names for the operator approval page (routes/inregistrare/operator.py,
# slice 0075-05): the same identity check and the same audit journal, not copies.
verify_operator = _verify_operator
log_action = _log_action


def _account_state_or_error(username):
    """-> ((must_change, auth_version), None) or (None, error response)."""
    try:
        return account_state.get_state(username), None
    except mysql.connector.Error as err:
        logger.error("account state read failed: %s", err)
        return None, (jsonify({"error": "Eroare la autentificare."}), 500)


def _restricted_login_response(username, version, machine, ip):
    """The password is right but it is the INITIAL one: the only session issued is the
    short-lived password_change scope; no unit list, no context, no data access."""
    token, _sess = STORE.create(username=username, password="", id_unitate=0, db_name="",
                                ctx={}, pcname=machine, scope=SCOPE_PASSWORD_CHANGE,
                                auth_version=version)
    logger.info("AUTH_PASSWORD_CHANGE_REQUIRED pid=%s token8=%s un=%s", os.getpid(), token[:8], username)
    _log_action(username, None, "PASSWORD_CHANGE_REQUIRED", masina=machine, ip=ip)
    return jsonify({"password_change_required": True, "Token": token, "units": []}), 200


# ---------------------------------------------------------------------------
# Token guard for post-login endpoints.
# Rutele autentificate (logout / periods / last-ss) folosesc guard.require_session,
# care valideaza tokenul in STORE si aseaza g.session (obiect Session). Nu mai exista
# un decorator local + dict privat aici (vezi nota split-brain de mai sus).
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# POST /api/auth/units   (pre-auth)
# Body: { "username": "<email>", "password": "<pass>" }
# Returns the databases this user may open, with friendly names.
# ---------------------------------------------------------------------------
@auth_bp.route("/api/auth/units", methods=["POST"])
def auth_units():
    data = request.get_json(silent=True) or {}
    username = (data.get("username") or "").strip().lower()
    password = data.get("password") or ""

    if not username or not password:
        return jsonify({"error": "Utilizator și parolă obligatorii."}), 400

    # Anti-forta-bruta: blocam INAINTE de a atinge MariaDB (o incercare blocata nu
    # consuma o conexiune de verificare). request.remote_addr = IP-ul real (ProxyFix).
    ip = request.remote_addr
    if LIMITER.is_blocked(ip, username):
        _log_action(username, None, "AUTH_BLOCKED", detalii="units",
                    rezultat="EROARE", ip=ip)
        return jsonify({"error": _RATE_LIMIT_MSG}), 429

    if not _verify_operator(username, password):
        LIMITER.record_failure(ip, username)
        _log_action(username, None, "AUTH_FAIL", detalii="units",
                    rezultat="EROARE", ip=ip)
        return jsonify({"error": "Utilizator sau parolă incorecte."}), 401

    # Parola corecta: stergem contoarele (login reusit reseteaza ambele bucket-uri).
    LIMITER.record_success(ip, username)

    state, err_resp = _account_state_or_error(username)
    if err_resp is not None:
        return err_resp
    if state[0]:
        return _restricted_login_response(username, state[1], (data.get("machine") or "").strip(), ip)

    conn = None
    try:
        conn = get_kbot_comun_connection()
        cursor = conn.cursor(dictionary=True)   # dictionary=True -> rows as {col: value}
        cursor.execute(
            """
            SELECT ua.DC AS DC, u.NumeUnitate AS NumeUnitate
            FROM Unitati_Utilizatori AS ua
            JOIN Unitati             AS u ON u.DC = ua.DC
            WHERE ua.UN = %s
            ORDER BY u.NumeUnitate
            """,
            (username,),                        # %s is a placeholder — value passed
                                                # separately so it can't be SQL-injected
        )
        units = cursor.fetchall()
        return jsonify({"units": units}), 200
    except mysql.connector.Error as err:
        logger.error("auth_units DB error: %s", err)
        return jsonify({"error": "Eroare la citirea unităților."}), 500
    finally:
        if conn is not None and conn.is_connected():
            conn.close()


# ---------------------------------------------------------------------------
# POST /api/auth/login   (pre-auth)
# Body: { "username", "password", "db_name", "machine" }
# Re-verifies identity, checks the user is granted that database, mints a token.
# ---------------------------------------------------------------------------
@auth_bp.route("/api/auth/login", methods=["POST"])
def auth_login():
    data = request.get_json(silent=True) or {}
    username = (data.get("username") or "").strip().lower()
    password = data.get("password") or ""
    db_name  = (data.get("db_name") or "").strip()
    machine  = (data.get("machine") or "").strip()

    if not username or not password or not db_name:
        return jsonify({"error": "Date de autentificare incomplete."}), 400

    # Anti-forta-bruta: acelasi LIMITER ca /units (aceeasi cheie IP + (IP,utilizator)),
    # deci esecurile de pe cele doua rute se aduna spre acelasi prag.
    ip = request.remote_addr
    if LIMITER.is_blocked(ip, username):
        _log_action(username, db_name, "AUTH_BLOCKED", detalii="login",
                    rezultat="EROARE", masina=machine, ip=ip)
        return jsonify({"error": _RATE_LIMIT_MSG}), 429

    if not _verify_operator(username, password):
        LIMITER.record_failure(ip, username)
        _log_action(username, db_name, "AUTH_FAIL", detalii="login",
                    rezultat="EROARE", masina=machine, ip=ip)
        return jsonify({"error": "Utilizator sau parolă incorecte."}), 401

    # Parola corecta: stergem contoarele (accesul refuzat pe unitate, 403 de mai jos,
    # NU e esec de credentiale, deci nu conteaza la brute-force).
    LIMITER.record_success(ip, username)

    state, err_resp = _account_state_or_error(username)
    if err_resp is not None:
        return err_resp
    if state[0]:
        return _restricted_login_response(username, state[1], machine, ip)
    auth_version = state[1]

    conn = None
    try:
        conn = get_kbot_comun_connection()
        cursor = conn.cursor(dictionary=True)

        # Authorization: is this user actually granted this database?
        cursor.execute(
            "SELECT Rol, LastSS FROM Unitati_Utilizatori WHERE UN = %s AND DC = %s",
            (username, db_name),
        )
        access = cursor.fetchone()
        if access is None:
            _log_action(username, db_name, "ACCESS_DENIED",
                        rezultat="EROARE", masina=machine, ip=request.remote_addr)
            return jsonify({"error": "Nu aveți acces la această unitate."}), 403

        # Unit details (friendly name + CF).
        cursor.execute(
            "SELECT NumeUnitate, CF FROM Unitati WHERE DC = %s",
            (db_name,),
        )
        unit = cursor.fetchone()
        if unit is None:
            # Roster points at a DC that is not registered — a data problem.
            logger.error("login: DC %s in Unitati_Utilizatori but missing from Unitati", db_name)
            return jsonify({"error": "Unitate neconfigurată."}), 500
    except mysql.connector.Error as err:
        logger.error("auth_login DB error: %s", err)
        return jsonify({"error": "Eroare la autentificare."}), 500
    finally:
        if conn is not None and conn.is_connected():
            conn.close()

    # SessionContext returnat clientului = si contextul pastrat pe sesiune (ctx).
    session_context = {
        "DbName": db_name,
        "NumeUnitate": unit["NumeUnitate"],
        "CF": unit["CF"],
        "Role": access["Rol"],
    }
    # Mint in STORE (unica sursa de adevar). SECURITY (R2): NU pastram parola pe
    # sesiune (option A o arunca dupa verificare) — password="".
    token, _sess = STORE.create(
        username=username, password="", id_unitate=0,
        db_name=db_name, ctx=session_context, pcname=machine,
        scope=SCOPE_FULL, auth_version=auth_version,
    )

    # Log de succes autoexplicativ (pereche cu logul de 401 din guard): daca PID-ul
    # de la login difera de PID-ul de la un 401 imediat, e semn de multi-worker.
    # SECURITY (R1): doar primele 8 caractere ale tokenului.
    logger.info("AUTH_LOGIN pid=%s token8=%s store_size=%s un=%s dc=%s",
                os.getpid(), token[:8], STORE.size(), username, db_name)

    _log_action(username, db_name, "LOGIN", masina=machine, ip=request.remote_addr)

    return jsonify({
        "Token": token,
        "SessionContext": session_context,
        "LastSS": access["LastSS"],             # runtime hint for the main form (may be null)
    }), 200


@auth_bp.route("/api/auth/session/robot", methods=["POST"])
@require_session
def auth_session_robot():
    """Slice 0097-16: {"working": true} when the FOREXE robot starts, false when it ends or fails.
    Two requests per run, no heartbeat; see session_store.set_hold."""
    working = (request.get_json(silent=True) or {}).get("working")
    if not isinstance(working, bool):
        return json_response({"error": "Cerere incompletă."}, 400)
    STORE.set_hold(g.session_token, working)
    return jsonify({"ok": True})


# ---------------------------------------------------------------------------
# POST /api/auth/logout   (token)
# ---------------------------------------------------------------------------
@auth_bp.route("/api/auth/logout", methods=["POST"])
@require_session_any_scope
def auth_logout():
    s = g.session
    STORE.revoke(g.session_token)
    _log_action(s.username, s.db_name, "LOGOUT",
                masina=s.pcname, ip=request.remote_addr)
    return jsonify({"ok": True}), 200


# ---------------------------------------------------------------------------
# GET /api/auth/my-units   (token)   -- slice 0097
# Every unit the logged-in user may open, for the unit selector in the caption bar.
# The user comes from the session, never from the request.
# ---------------------------------------------------------------------------
@auth_bp.route("/api/auth/my-units", methods=["GET"])
@require_session
def auth_my_units():
    username = g.session.username
    conn = None
    try:
        conn = get_kbot_comun_connection()
        cursor = conn.cursor(dictionary=True)
        cursor.execute(
            """
            SELECT Unitati.DC AS DC, Unitati.NumeUnitate AS NumeUnitate, Unitati.CF AS CF,
                   Unitati_Utilizatori.UN AS UN, Unitati_Utilizatori.Rol AS Rol
            FROM Unitati_Utilizatori
            INNER JOIN Unitati ON Unitati_Utilizatori.DC = Unitati.DC
            WHERE Unitati_Utilizatori.UN = %s
            ORDER BY Unitati.NumeUnitate
            """,
            (username,),
        )
        return jsonify({"units": cursor.fetchall()}), 200
    except mysql.connector.Error as err:
        logger.error("auth_my_units DB error: %s", err)
        return jsonify({"error": "Eroare la citirea unităților."}), 500
    finally:
        if conn is not None and conn.is_connected():
            conn.close()


# ---------------------------------------------------------------------------
# POST /api/auth/switch-unit   (token)   -- slice 0097
# Body: { "db_name": "<DC>", "machine": "<pc>" }
# Opens ANOTHER unit of the same user without the password: the live token already proves
# the identity (as for /periods). Same authorization check and same answer as /login; the
# old token is revoked, so one K-BOT keeps one session.
# ---------------------------------------------------------------------------
@auth_bp.route("/api/auth/switch-unit", methods=["POST"])
@require_session
def auth_switch_unit():
    s = g.session
    old_token = g.session_token
    data = request.get_json(silent=True) or {}
    db_name = (data.get("db_name") or "").strip()
    machine = (data.get("machine") or s.pcname or "").strip()
    if not db_name:
        return jsonify({"error": "Lipsește 'db_name'."}), 400

    username = s.username
    conn = None
    try:
        conn = get_kbot_comun_connection()
        cursor = conn.cursor(dictionary=True)
        cursor.execute(
            "SELECT Rol, LastSS FROM Unitati_Utilizatori WHERE UN = %s AND DC = %s",
            (username, db_name),
        )
        access = cursor.fetchone()
        if access is None:
            _log_action(username, db_name, "ACCESS_DENIED", detalii="switch-unit",
                        rezultat="EROARE", masina=machine, ip=request.remote_addr)
            return jsonify({"error": "Nu aveți acces la această unitate."}), 403
        cursor.execute("SELECT NumeUnitate, CF FROM Unitati WHERE DC = %s", (db_name,))
        unit = cursor.fetchone()
        if unit is None:
            logger.error("switch-unit: DC %s in Unitati_Utilizatori but missing from Unitati", db_name)
            return jsonify({"error": "Unitate neconfigurată."}), 500
    except mysql.connector.Error as err:
        logger.error("auth_switch_unit DB error: %s", err)
        return jsonify({"error": "Eroare la schimbarea unității."}), 500
    finally:
        if conn is not None and conn.is_connected():
            conn.close()

    session_context = {
        "DbName": db_name,
        "NumeUnitate": unit["NumeUnitate"],
        "CF": unit["CF"],
        "Role": access["Rol"],
    }
    token, _sess = STORE.create(
        username=username, password="", id_unitate=0,
        db_name=db_name, ctx=session_context, pcname=machine,
        scope=SCOPE_FULL, auth_version=s.auth_version,
    )
    STORE.revoke(old_token)
    logger.info("AUTH_SWITCH_UNIT pid=%s token8=%s un=%s %s -> %s",
                os.getpid(), token[:8], username, s.db_name, db_name)
    _log_action(username, db_name, "SWITCH_UNIT", tinta=s.db_name,
                masina=machine, ip=request.remote_addr)

    return jsonify({
        "Token": token,
        "SessionContext": session_context,
        "LastSS": access["LastSS"],
    }), 200


# ---------------------------------------------------------------------------
# GET /api/auth/periods?db_name=<DC>   (token)
# Year / SS / CodProgram catalog for the main-form combos.
# ---------------------------------------------------------------------------
@auth_bp.route("/api/auth/periods", methods=["GET"])
@require_session
def auth_periods():
    db_name = (request.args.get("db_name") or "").strip()
    if not db_name:
        return jsonify({"error": "Lipsește 'db_name'."}), 400

    # A user may only read periods for the database they are logged into. Corp cu
    # cod-motiv (CONTEXT_MISMATCH) + diacritice literale, ca restul stratului auth.
    if db_name != g.session.db_name:
        return json_response(
            {"error": "Acces interzis pentru această unitate.",
             "reason": REASON_CONTEXT_MISMATCH}, 403)

    conn = None
    try:
        conn = get_kbot_comun_connection()
        cursor = conn.cursor(dictionary=True)
        cursor.execute(
            """
            SELECT AN, SS, CodProgram
            FROM Unitati_Ani
            WHERE DC = %s
            ORDER BY AN DESC, SS
            """,
            (db_name,),
        )
        periods = cursor.fetchall()
        return jsonify({"periods": periods}), 200
    except mysql.connector.Error as err:
        logger.error("auth_periods DB error: %s", err)
        return jsonify({"error": "Eroare la citirea perioadelor."}), 500
    finally:
        if conn is not None and conn.is_connected():
            conn.close()


# ---------------------------------------------------------------------------
# POST /api/auth/last-ss   (token)
# Body: { "ss": "<SS>" }
# Remembers the SS for THIS user on THIS database. The (user, database) come
# from the token's session, never from the client, so a user can't write another
# user's row.
# ---------------------------------------------------------------------------
@auth_bp.route("/api/auth/last-ss", methods=["POST"])
@require_session
def auth_last_ss():
    data = request.get_json(silent=True) or {}
    ss = (data.get("ss") or "").strip()
    if not ss:
        return jsonify({"error": "Lipsește 'ss'."}), 400

    un = g.session.username
    dc = g.session.db_name

    # Validate SS is a real SS for this database.
    rconn = None
    try:
        rconn = get_kbot_comun_connection()
        rcur = rconn.cursor()
        rcur.execute(
            "SELECT 1 FROM Unitati_Ani WHERE DC = %s AND SS = %s LIMIT 1",
            (dc, ss),
        )
        known_ss = rcur.fetchone() is not None
    except mysql.connector.Error as err:
        logger.error("auth_last_ss validate error: %s", err)
        return jsonify({"error": "Eroare la validarea SS."}), 500
    finally:
        if rconn is not None and rconn.is_connected():
            rconn.close()

    if not known_ss:
        return jsonify({"error": "SS necunoscut pentru această unitate."}), 400

    # Write on a transactional connection (the read above is autocommit).
    wconn = None
    try:
        wconn = get_kbot_connection(COMMON_DB)  # contul de serviciu al serverului K-BOT
        wcur = wconn.cursor()
        wcur.execute(
            "UPDATE Unitati_Utilizatori SET LastSS = %s WHERE UN = %s AND DC = %s",
            (ss, un, dc),
        )
        wconn.commit()
        _log_action(un, dc, "SS_CHANGE", tinta=ss,
                    masina=g.session.pcname, ip=request.remote_addr)
        return jsonify({"ok": True}), 200
    except mysql.connector.Error as err:
        if wconn is not None:
            wconn.rollback()
        logger.error("auth_last_ss write error: %s", err)
        return jsonify({"error": "Eroare la salvarea SS."}), 500
    finally:
        if wconn is not None and wconn.is_connected():
            wconn.close()


# ---------------------------------------------------------------------------
# Password change (slice 0072): two factors, two calls, both on the bearer token.
# ---------------------------------------------------------------------------
_PWD_CODE_NOTE = "pwd_code"          # session-note name (routes.auth.session_store)
_PWD_CODE_TTL = 10 * 60              # seconds a code stays valid
_PWD_CODE_MAX_ATTEMPTS = 5           # wrong codes before the code is thrown away
_PWD_MAX_LENGTH = 256                # payload sanity limit
_ER_NOT_VALID_PASSWORD = 1819        # MariaDB: password rejected by a validation plugin
_PWD_CHANGE_MSG_NOT_CONFIGURED = (
    "Trimiterea e-mailului nu este configurată pe server. "
    "Contactați administratorul."
)


def _policy_failed(policy, violations):
    msg = "Parola nouă nu respectă cerințele serverului."
    if not violations:
        msg = ("Serverul a refuzat parola din cauza unor cerințe suplimentare "
               "(de exemplu o parolă prea comună sau folosită deja).")
    return json_response({"error": msg, "reason": "PASSWORD_POLICY_FAILED",
                          "violations": violations, "policy": policy}, 400)


def _hash_code(code: str) -> str:
    # The code is a 6-digit secret with a 10-minute life; a plain hash is enough to keep it
    # out of the store in clear, and hmac.compare_digest keeps the comparison constant-time.
    return hashlib.sha256(code.encode("utf-8")).hexdigest()


def _set_operator_password(host, port, username, current_password, new_password):
    """
    Connects AS the operator (which proves the current password once more) and changes
    their own password. No default database, no service account, no privilege needed:
    MariaDB lets any account change its own password.
    Raises mysql.connector.Error on any refusal.
    """
    conn = None
    try:
        conn = mysql.connector.connect(
            host=host, port=port, user=username, password=current_password,
            connection_timeout=10, time_zone="+00:00",
        )
        cur = conn.cursor()
        cur.execute("SET PASSWORD = PASSWORD(%s)", (new_password,))
        conn.commit()
    finally:
        if conn is not None and conn.is_connected():
            conn.close()


@auth_bp.route("/api/auth/password/policy", methods=["GET"])
@require_session_any_scope
def auth_password_policy():
    """The server's REAL password requirements (read from MariaDB, never a copy in the client)."""
    try:
        return jsonify({"policy": password_policy.read_policy()}), 200
    except mysql.connector.Error as err:
        logger.error("password policy read failed: %s", err)
        return jsonify({"error": "Cerințele de parolă nu au putut fi citite de pe server."}), 500


@auth_bp.route("/api/auth/password/code", methods=["POST"])
@require_session_any_scope
def auth_password_code():
    """
    Body: { "current_password": "<pass>" }
    Checks the current password (rate-limited like login), then e-mails a one-time
    code to the operator's address and keeps its hash on the session for _PWD_CODE_TTL.
    Answer: { "email_masked": "a***@domain", "expires_in": 600 }
    """
    data = request.get_json(silent=True) or {}
    current_password = data.get("current_password") or ""
    if not current_password:
        return jsonify({"error": "Introduceți parola actuală."}), 400

    s = g.session
    username = s.username
    ip = request.remote_addr

    if LIMITER.is_blocked(ip, username):
        _log_action(username, s.db_name or None, "AUTH_BLOCKED", detalii="password/code",
                    rezultat="EROARE", masina=s.pcname, ip=ip)
        return jsonify({"error": _RATE_LIMIT_MSG}), 429

    if not mailer.is_configured():
        # Said BEFORE the password check: no point in spending a MariaDB login on a
        # request that cannot go anywhere.
        return jsonify({"error": _PWD_CHANGE_MSG_NOT_CONFIGURED}), 503

    if not _verify_operator(username, current_password):
        LIMITER.record_failure(ip, username)
        _log_action(username, s.db_name or None, "AUTH_FAIL", detalii="password/code",
                    rezultat="EROARE", masina=s.pcname, ip=ip)
        return jsonify({"error": "Parola actuală este incorectă."}), 401
    LIMITER.record_success(ip, username)

    code = f"{secrets.randbelow(1_000_000):06d}"
    try:
        mailer.send_password_code(username, code, _PWD_CODE_TTL // 60)
    except mailer.MailNotConfigured:
        return jsonify({"error": _PWD_CHANGE_MSG_NOT_CONFIGURED}), 503
    except Exception as err:   # smtplib / socket: the operator must know nothing arrived
        logger.error("password code mail failed for %s: %s", mailer.mask_address(username), err)
        _log_action(username, s.db_name or None, "PASSWORD_CODE", detalii="mail failed",
                    rezultat="EROARE", masina=s.pcname, ip=ip)
        return jsonify({"error": "E-mailul cu codul nu a putut fi trimis. Reîncercați mai târziu."}), 502

    # Only the hash is kept; a fresh request replaces the previous code.
    STORE.put_note(g.session_token, _PWD_CODE_NOTE,
                   {"hash": _hash_code(code), "attempts": 0, "issued_at": time.time()},
                   _PWD_CODE_TTL)
    _log_action(username, s.db_name or None, "PASSWORD_CODE", masina=s.pcname, ip=ip)
    return jsonify({"email_masked": mailer.mask_address(username),
                    "expires_in": _PWD_CODE_TTL}), 200


@auth_bp.route("/api/auth/password/change", methods=["POST"])
@require_session_any_scope
def auth_password_change():
    """
    Body: { "current_password", "code", "new_password" }
    Verifies the code kept on the session, checks the new password, changes it on the
    K-BOT server AS the operator, then best-effort on the legacy server.
    Answer: { "ok": true, "legacy_updated": true|false }
    """
    data = request.get_json(silent=True) or {}
    current_password = data.get("current_password") or ""
    code = (data.get("code") or "").strip()
    new_password = data.get("new_password") or ""

    s = g.session
    username = s.username
    ip = request.remote_addr

    if not current_password or not code or not new_password:
        return jsonify({"error": "Completați parola actuală, codul primit și parola nouă."}), 400
    if len(new_password) > _PWD_MAX_LENGTH or len(current_password) > _PWD_MAX_LENGTH:
        return jsonify({"error": "Parola este prea lungă."}), 400
    if new_password == current_password:
        return jsonify({"error": "Parola nouă trebuie să difere de cea actuală."}), 400

    # The server's real policy, judged BEFORE anything is spent: every missing requirement at once.
    try:
        policy = password_policy.read_policy()
    except mysql.connector.Error as err:
        logger.error("password policy read failed: %s", err)
        return jsonify({"error": "Cerințele de parolă nu au putut fi citite de pe server."}), 500
    violations = password_policy.evaluate(new_password, policy)
    if violations:
        return _policy_failed(policy, violations), 400

    note = STORE.get_note(g.session_token, _PWD_CODE_NOTE)
    if note is None:
        return jsonify({"error": "Codul a expirat sau nu a fost cerut. Cereți un cod nou."}), 400
    if not hmac.compare_digest(note.get("hash", ""), _hash_code(code)):
        attempts = int(note.get("attempts", 0)) + 1
        if attempts >= _PWD_CODE_MAX_ATTEMPTS:
            STORE.delete_note(g.session_token, _PWD_CODE_NOTE)
            _log_action(username, s.db_name or None, "PASSWORD_CHANGE", detalii="code attempts exhausted",
                        rezultat="EROARE", masina=s.pcname, ip=ip)
            return jsonify({"error": "Prea multe coduri greșite. Cereți un cod nou."}), 400
        remaining = _PWD_CODE_TTL - int(time.time() - float(note.get("issued_at", time.time())))
        note["attempts"] = attempts
        STORE.put_note(g.session_token, _PWD_CODE_NOTE, note, max(1, remaining))
        return jsonify({"error": "Codul de confirmare este greșit."}), 400

    # The code is right: change the password on the K-BOT server, as the operator.
    kbot_host, kbot_port = kbot_server_address()
    try:
        _set_operator_password(kbot_host, kbot_port, username, current_password, new_password)
    except mysql.connector.Error as err:
        if getattr(err, "errno", None) == _ER_NOT_VALID_PASSWORD:
            # The policy changed between display and submit, or an extra plugin refused it.
            # The code is NOT spent; the answer carries the CURRENT policy.
            try:
                policy = password_policy.read_policy()
            except mysql.connector.Error:
                policy = None
            violations = password_policy.evaluate(new_password, policy) if policy else []
            return _policy_failed(policy, violations), 400
        if getattr(err, "errno", None) == _ER_ACCESS_DENIED:
            LIMITER.record_failure(ip, username)
            _log_action(username, s.db_name or None, "AUTH_FAIL", detalii="password/change",
                        rezultat="EROARE", masina=s.pcname, ip=ip)
            return jsonify({"error": "Parola actuală este incorectă."}), 401
        logger.error("password change failed for %s: %s", mailer.mask_address(username), err)
        _log_action(username, s.db_name or None, "PASSWORD_CHANGE", detalii=str(err)[:200],
                    rezultat="EROARE", masina=s.pcname, ip=ip)
        return jsonify({"error": "Parola nu a putut fi schimbată pe server."}), 500

    # Done on the authoritative server: the code is spent whatever happens next.
    STORE.delete_note(g.session_token, _PWD_CODE_NOTE)

    # Same account on the legacy server (Access clients): best effort, reported honestly.
    legacy_updated = False
    try:
        legacy_host, legacy_port = legacy_server_address()
        _set_operator_password(legacy_host, legacy_port, username, current_password, new_password)
        legacy_updated = True
    except Exception as err:
        logger.warning("legacy password change skipped for %s: %s",
                       mailer.mask_address(username), err)

    _log_action(username, s.db_name or None, "PASSWORD_CHANGE",
                detalii=("legacy ok" if legacy_updated else "legacy NOT updated"),
                masina=s.pcname, ip=ip)

    # Finish: clear MustChangePassword, bump AuthVersion, kill EVERY old session of the account.
    was_restricted = s.scope != SCOPE_FULL
    try:
        account_state.complete_change(username)
        _must, new_version = account_state.get_state(username)
    except mysql.connector.Error as err:
        logger.error("password changed but account state not updated for %s: %s",
                     mailer.mask_address(username), err)
        STORE.revoke_user(username)
        return jsonify({"error": "Parola a fost schimbată, dar contul nu a putut fi actualizat. "
                                 "Autentificați-vă din nou cu parola nouă."}), 500
    STORE.revoke_user(username)

    answer = {"ok": True, "legacy_updated": legacy_updated, "relogin_required": was_restricted}
    if not was_restricted:
        # A voluntary change from a normal session: hand back a fresh token of the same
        # unit so the operator keeps working without logging in again.
        token, _sess = STORE.create(username=username, password="", id_unitate=0,
                                    db_name=s.db_name, ctx=s.ctx, pcname=s.pcname,
                                    scope=SCOPE_FULL, auth_version=new_version)
        answer["Token"] = token
    return jsonify(answer), 200
