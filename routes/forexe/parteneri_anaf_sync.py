# routes/forexe/parteneri_anaf_sync.py
"""
«Selecteaza Parteneri Sincronizare Anaf» / «Sincronizeaza ANAF» of the «Parteneri» window (slice 0093-02, operator 03.11.2026; the
supplier of AVACONT_COMUN.Furnizori since slice AV19-05): the data of ONE partner's supplier are read again from ANAF.

    POST /api/forexe/nomenclatoare/parteneri/<id_partener>/anaf-sync
        -> 200 { "rezultat": "ok" | "negasit" | "incomplet" | "cod_invalid", "id_furnizor": n | null,
                 "denumire": "...", "adresa": "...", "modificat": true|false, "sincronizat": "yyyy-mm-dd hh:mm:ss" | null }
        -> 404 the partner is gone | 502 ANAF down | 500 error

The window calls it once per ticked partner, one after the other, so it can show the progress and stop on the first
«ANAF down». One call = at most one ANAF request.

RULES
  * An internal partner (Tip 2, or the unit's own code) and a scholarship beneficiary (Tip 3) are never synchronised: refused, nothing asked.
  * Only a fiscal code that is a firm's (2 to 10 digits, «RO» and spaces ignored) can have a supplier; anything else (a CNP, text) is «cod_invalid»
    and nothing is asked.
  * "ok" = the supplier of the code is in Furnizori with ANAF's data: written now, or the stored answer when it is younger than a month (H33).
    The partner row receives it (IdFurnizor, with its own accounts) and so do the other rows of the same code that have none yet (H20).
    The NAME and the ADDRESS of the partner row are NOT changed: the local denomination is the operator's (H19). "negasit" / "incomplet" /
    "cod_invalid" change nothing, and the partner stays without a supplier, so «Selecteaza TOTI partenerii NESINCRONIZATI» finds it again.
  * The calls are spaced at least _MIN_GAP seconds apart (per server process) when ANAF is asked. UNVERIFIED: ANAF's rate limit on v9; one
    request per second is the figure usually quoted for this service.
"""
import logging
import threading
import time

import mysql.connector
from flask import g

from routes.auth.guard import require_session
from utils import furnizori
from utils import partner_accounts as accounts
from utils.database import get_kbot_connection

from . import forexe_bp
from .parteneri_edit import _bind_same_code, _json_utf8, _rollback, _text

logger = logging.getLogger(__name__)

_MIN_GAP = 1.1

_gap_lock = threading.Lock()
_last_call = 0.0

_SQL_ONE = "SELECT IdPartener, CodFiscal, Tip, IdFurnizor FROM Parteneri WHERE IdPartener = %s"


def _wait_turn():
    """Keeps two ANAF requests of this process at least _MIN_GAP seconds apart."""
    global _last_call
    with _gap_lock:
        pause = _MIN_GAP - (time.monotonic() - _last_call)
        if pause > 0:
            time.sleep(pause)
        _last_call = time.monotonic()


@forexe_bp.route("/api/forexe/nomenclatoare/parteneri/<int:id_partener>/anaf-sync", methods=["POST"])
@require_session
def post_partener_anaf_sync(id_partener):
    """Reads the supplier of one partner again from ANAF (or uses the answer stored for less than a month) and binds the partner to it."""
    db_name = g.session.db_name
    conn = None
    try:
        conn = get_kbot_connection(db_name)
        conn.autocommit = False
        cursor = conn.cursor(dictionary=True, buffered=True)
        if not conn.in_transaction:
            conn.start_transaction()
        cursor.execute(_SQL_ONE, (id_partener,))
        stored = cursor.fetchone()
        if stored is None:
            _rollback(conn)
            return _json_utf8({"error": "Partenerul nu mai există în baza de date."}, 404)

        unit_cf = accounts.unit_cui(cursor, db_name)
        if _text(stored["Tip"]) == "3" or accounts.is_internal(stored["Tip"], stored["CodFiscal"], unit_cf):
            _rollback(conn)
            return _json_utf8({"error": "Partenerii interni și beneficiarii de burse nu se sincronizează cu ANAF."}, 400)

        before = furnizori.find(cursor, stored["CodFiscal"])
        if before is None or not before["proaspat"]:
            _wait_turn()
        supplier, status = furnizori.synchronize(cursor, stored["CodFiscal"])
        if status == "indisponibil":
            _rollback(conn)
            return _json_utf8({"error": "Serverul ANAF nu răspunde acum."}, 502)
        if supplier is None:
            _rollback(conn)
            return _json_utf8({"rezultat": status, "id_furnizor": None, "modificat": False, "sincronizat": None}, 200)

        changed = before is None or (before["denumire"], before["adresa"]) != (supplier["denumire"], supplier["adresa"])
        if stored["IdFurnizor"] is None or int(stored["IdFurnizor"]) != supplier["id_furnizor"]:
            accounts.attach_supplier(cursor, id_partener, supplier["id_furnizor"])
            changed = True
        _bind_same_code(cursor, supplier["id_furnizor"], stored["CodFiscal"], unit_cf, id_partener)
        conn.commit()
        logger.info("[forexe.parteneri_anaf_sync] %s: partner %s -> supplier %s (changed=%s)", db_name, id_partener,
                    supplier["id_furnizor"], changed)
        return _json_utf8({"rezultat": "ok", "id_furnizor": supplier["id_furnizor"], "denumire": supplier["denumire"],
                           "adresa": supplier["adresa"], "modificat": changed, "sincronizat": supplier["sincronizat"]}, 200)
    except mysql.connector.Error as e:
        _rollback(conn)
        logger.error("[forexe.parteneri_anaf_sync] %s/%s: %s", db_name, id_partener, e, exc_info=True)
        return _json_utf8({"error": f"Eroare la sincronizarea cu ANAF: {e}"}, 500)
    except Exception as e:
        _rollback(conn)
        logger.error("[forexe.parteneri_anaf_sync] %s/%s: %s", db_name, id_partener, e, exc_info=True)
        return _json_utf8({"error": f"Eroare la sincronizarea cu ANAF: {e}"}, 500)
    finally:
        if conn is not None:
            conn.close()
