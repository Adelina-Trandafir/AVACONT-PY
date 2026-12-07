"""Slice 0131: the type of an angajament (FX_Angajamente.IdTip -> AVACONT_COMUN.FX_TipAngajament).

    GET  /api/forexe/ddf/tipuri-angajament -> {"tipuri": [{"id_tip", "denumire"}]}
    POST /api/forexe/ddf/tipuri-angajament {"cod", "id_tip": n|null} -> the same two fields (0131-04, the tree)

The POST sits in the DDF area on purpose: a restricted role (ddf_flux_core.refuza_restrans) reads the list
but cannot write.

NULL = an ordinary angajament, per supplier. The old «Salarii» columns of FX_Angajamente and FX_DDF
are no longer read or written. SQL: sql/0131_01_*.sql.
"""
import json
import logging

from flask import current_app, g, request

from routes.auth.guard import require_session
from utils.database import get_kbot_comun_connection, get_kbot_connection

from . import forexe_bp

logger = logging.getLogger(__name__)

_SQL_TIPURI = "SELECT IdTip, Denumire FROM AVACONT_COMUN.FX_TipAngajament ORDER BY IdTip"
_SQL_ARE_COLOANA = (
    "SELECT COUNT(*) AS n FROM information_schema.COLUMNS "
    "WHERE TABLE_SCHEMA = %s AND TABLE_NAME = 'FX_Angajamente' AND COLUMN_NAME = 'IdTip'"
)


class TipInvalid(Exception):
    """The type cannot be saved; the message is shown to the operator."""


def _json_utf8(payload, status):
    body = json.dumps(payload, ensure_ascii=False)
    return current_app.response_class(body, status=status, mimetype="application/json")


def _are_coloana(cursor, db_name: str) -> bool:
    """Whether the unit has FX_Angajamente.IdTip yet. The cursor is a dictionary one."""
    cursor.execute(_SQL_ARE_COLOANA, (db_name,))
    return int((cursor.fetchone() or {}).get("n") or 0) > 0


def citeste_id_tip(cursor, db_name: str, cod: str):
    """The type of the angajament, or None (no type, no row, or the column is not there yet)."""
    if not _are_coloana(cursor, db_name):
        return None
    cursor.execute("SELECT IdTip FROM FX_Angajamente WHERE CodAngajament = %s", (cod,))
    value = (cursor.fetchone() or {}).get("IdTip")
    return int(value) if value is not None else None


def scrie_id_tip(cursor, db_name: str, cod: str, antet: dict) -> None:
    """Writes the type sent by the editor, inside the save's transaction.

    A header WITHOUT the key «id_tip» comes from a client that does not know the type: the stored
    value is left as it is. None clears the type.
    """
    if "id_tip" not in antet:
        return
    value = antet.get("id_tip")
    if value is not None and (isinstance(value, bool) or not isinstance(value, int) or value <= 0):
        raise TipInvalid("Tipul angajamentului nu este valid.")
    if not _are_coloana(cursor, db_name):
        if value is None:
            return
        raise TipInvalid(
            "Baza de date nu are încă tipul angajamentului. Rulați sql/0131_01_sursa_idtip.sql "
            "și sincronizați unitățile.")
    cursor.execute("UPDATE FX_Angajamente SET IdTip = %s WHERE CodAngajament = %s", (value, cod))


@forexe_bp.route("/api/forexe/ddf/tipuri-angajament", methods=["GET"])
@require_session
def get_tipuri_angajament():
    """The list of types, for the combo of the DDF editor."""
    conn = None
    try:
        conn = get_kbot_comun_connection()
        cursor = conn.cursor(dictionary=True)
        cursor.execute(_SQL_TIPURI)
        rows = [{"id_tip": int(r["IdTip"]), "denumire": r["Denumire"]} for r in cursor.fetchall()]
        return _json_utf8({"tipuri": rows}, 200)
    except Exception as e:
        logger.error(f"[forexe.tipuri_angajament] {e}", exc_info=True)
        return _json_utf8({"error": f"Eroare la citirea tipurilor de angajament: {e}"}, 500)
    finally:
        if conn is not None:
            conn.close()


@forexe_bp.route("/api/forexe/ddf/tipuri-angajament", methods=["POST"])
@require_session
def post_tip_angajament():
    """Sets (or clears) the type of one angajament."""
    body = request.get_json(silent=True)
    if not isinstance(body, dict) or "id_tip" not in body:
        return _json_utf8({"error": "Corp JSON lipsă sau nevalid."}, 400)
    cod = str(body.get("cod") or "").strip()
    if not cod:
        return _json_utf8({"error": "Codul angajamentului lipsește."}, 400)

    db_name = g.session.db_name
    conn = None
    try:
        conn = get_kbot_connection(db_name)
        cursor = conn.cursor(dictionary=True)
        cursor.execute("SELECT 1 AS n FROM FX_Angajamente WHERE CodAngajament = %s LIMIT 1", (cod,))
        if not cursor.fetchone():
            return _json_utf8({"error": f"Angajamentul {cod} nu există."}, 404)
        scrie_id_tip(cursor, db_name, cod, body)
        conn.commit()
        logger.info("[forexe.tipuri_angajament] %s: %s -> IdTip %s", db_name, cod, body.get("id_tip"))
        return _json_utf8({"cod": cod, "id_tip": body.get("id_tip")}, 200)
    except TipInvalid as e:
        return _json_utf8({"error": str(e)}, 400)
    except Exception as e:
        logger.error("[forexe.tipuri_angajament] %s %s: %s", db_name, cod, e, exc_info=True)
        return _json_utf8({"error": f"Eroare la salvarea tipului angajamentului: {e}"}, 500)
    finally:
        if conn is not None:
            conn.close()
