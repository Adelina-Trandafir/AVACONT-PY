# routes/forexe/finantare_cont.py
"""
The Finantare.Org account of a unit (slice ORG0-01): the e-mail and the password the robot logs in with.

    GET  /api/forexe/finantare/cont          {"configurat", "email", "are_parola"}  -- NEVER the password
    PUT  /api/forexe/finantare/cont          {"email", "parola"?}  saves in place; an empty/absent "parola" keeps the stored one
    POST /api/forexe/finantare/cont/acces    {"email", "parola"}  for the robot, which runs on the client PC and has to type it

The password is a Fernet token in `ORG_FinantareCont.ParolaCriptata` (sql/ORG0_01), key EF_TOKEN_KEY (read from the environment
or the server's config, never written). It is never logged: no line here carries it, and nothing returns it except
`/cont/acces`, a POST (so it is not cached or kept in an access log's query string) for a logged-in session.

The restricted roles (Secretar, Administrator) have no access: the account is the unit's, not theirs to read.
"""
import logging
import os

from flask import g, request

from routes.auth.guard import require_session
from utils.database import get_kbot_connection

from . import forexe_bp
from .ddf_flux_core import ROLURI_RESTRANSE, json_utf8, rol_sesiune

logger = logging.getLogger(__name__)

_LIMITA_EMAIL = 255
_LIMITA_PAROLA = 200


def _cheie():
    import config    # the real one exists only on the server; read, never written
    for nume in ("EF_TOKEN_KEY", "ADE_MAIL_KEY"):
        valoare = str(os.environ.get(nume) or getattr(config, nume, "") or "").strip()
        if valoare:
            return valoare
    return ""


def _are_tabela(cursor, db_name):
    cursor.execute(
        "SELECT COUNT(*) FROM information_schema.TABLES WHERE TABLE_SCHEMA = %s AND TABLE_NAME = 'ORG_FinantareCont'",
        (db_name,))
    return cursor.fetchone()[0] > 0


def _refuza_rol():
    if rol_sesiune() in ROLURI_RESTRANSE:
        return json_utf8({"error": "Acțiune nepermisă pentru acest rol."}, 403)
    return None


def _fara_tabela():
    return json_utf8({"error": "Tabela contului Finantare.Org nu există pe această unitate "
                               "(scriptul ORG0_01 nu a ajuns pe baza unității)."}, 409)


@forexe_bp.route("/api/forexe/finantare/cont", methods=["GET"])
@require_session
def get_finantare_cont():
    """Is an account saved, and with which e-mail. The password is never in the answer."""
    refuz = _refuza_rol()
    if refuz is not None:
        return refuz
    db_name = g.session.db_name
    conn = None
    try:
        conn = get_kbot_connection(db_name)
        cursor = conn.cursor()
        if not _are_tabela(cursor, db_name):
            return _fara_tabela()
        cursor.execute("SELECT Email, ParolaCriptata FROM ORG_FinantareCont WHERE IdCont = 1")
        rand = cursor.fetchone()
        if rand is None:
            return json_utf8({"configurat": False, "email": "", "are_parola": False}, 200)
        return json_utf8({"configurat": True, "email": str(rand[0]), "are_parola": bool(rand[1])}, 200)
    except Exception as e:
        logger.error("[forexe.finantare_cont] GET: %s", e, exc_info=True)
        return json_utf8({"error": "Contul Finantare.Org nu a putut fi citit."}, 500)
    finally:
        if conn is not None:
            conn.close()


@forexe_bp.route("/api/forexe/finantare/cont", methods=["PUT"])
@require_session
def put_finantare_cont():
    """Saves the account in place. No password in the body = the stored one stays (only valid when one is stored)."""
    refuz = _refuza_rol()
    if refuz is not None:
        return refuz
    corp = request.get_json(silent=True) or {}
    email = str(corp.get("email") or "").strip()
    parola = str(corp.get("parola") or "")
    if not email or len(email) > _LIMITA_EMAIL:
        return json_utf8({"error": "E-mailul lipsește sau este prea lung."}, 400)
    if len(parola) > _LIMITA_PAROLA:
        return json_utf8({"error": "Parola este prea lungă."}, 400)

    db_name = g.session.db_name
    conn = None
    try:
        conn = get_kbot_connection(db_name)
        cursor = conn.cursor()
        if not _are_tabela(cursor, db_name):
            return _fara_tabela()
        if parola:
            from routes.efactura import cripto
            cheie = _cheie()
            if not cheie:
                return json_utf8({"error": "Serverul nu are cheia de criptare (EF_TOKEN_KEY). "
                                           "Cereți administratorului serverului să o configureze."}, 503)
            try:
                blob = cripto.encrypt(parola, cheie)
            except cripto.CriptoError as err:
                return json_utf8({"error": str(err)}, 503)
            cursor.execute(
                "INSERT INTO ORG_FinantareCont (IdCont, Email, ParolaCriptata) VALUES (1, %s, %s) "
                "ON DUPLICATE KEY UPDATE Email = VALUES(Email), ParolaCriptata = VALUES(ParolaCriptata)",
                (email, blob))
        else:
            cursor.execute("UPDATE ORG_FinantareCont SET Email = %s WHERE IdCont = 1", (email,))
            if cursor.rowcount == 0:
                cursor.execute("SELECT COUNT(*) FROM ORG_FinantareCont WHERE IdCont = 1")
                if cursor.fetchone()[0] == 0:
                    return json_utf8({"error": "Introdu și parola: contul nu a fost salvat încă."}, 400)
        conn.commit()
        logger.info("[forexe.finantare_cont] %s: cont salvat (parola schimbata: %s)", db_name, "da" if parola else "nu")
        return json_utf8({"salvat": True}, 200)
    except Exception as e:
        if conn is not None:
            try:
                conn.rollback()
            except Exception:
                logger.warning("[forexe.finantare_cont] rollback esuat dupa eroarea de mai jos", exc_info=True)
        logger.error("[forexe.finantare_cont] PUT: %s", type(e).__name__, exc_info=True)
        return json_utf8({"error": "Contul Finantare.Org nu a putut fi salvat."}, 500)
    finally:
        if conn is not None:
            conn.close()


@forexe_bp.route("/api/forexe/finantare/cont/acces", methods=["POST"])
@require_session
def post_finantare_cont_acces():
    """The e-mail and the CLEAR password, for the robot on the client PC. Nothing here is logged."""
    refuz = _refuza_rol()
    if refuz is not None:
        return refuz
    db_name = g.session.db_name
    conn = None
    try:
        conn = get_kbot_connection(db_name)
        cursor = conn.cursor()
        if not _are_tabela(cursor, db_name):
            return _fara_tabela()
        cursor.execute("SELECT Email, ParolaCriptata FROM ORG_FinantareCont WHERE IdCont = 1")
        rand = cursor.fetchone()
        if rand is None or not rand[1]:
            return json_utf8({"error": "Contul Finantare.Org nu este configurat (Setări › Finantare.Org)."}, 409)
        from routes.efactura import cripto
        cheie = _cheie()
        if not cheie:
            return json_utf8({"error": "Serverul nu are cheia de criptare (EF_TOKEN_KEY)."}, 503)
        try:
            parola = cripto.decrypt(str(rand[1]), cheie)
        except cripto.CriptoError:
            return json_utf8({"error": "Parola salvată nu mai poate fi citită (cheia serverului s-a schimbat). "
                                       "Introdu din nou parola în Setări › Finantare.Org."}, 409)
        return json_utf8({"email": str(rand[0]), "parola": parola}, 200)
    except Exception as e:
        logger.error("[forexe.finantare_cont] acces: %s", type(e).__name__, exc_info=True)
        return json_utf8({"error": "Contul Finantare.Org nu a putut fi citit."}, 500)
    finally:
        if conn is not None:
            conn.close()
