# routes/avacont/introducere_date/burse/burse.py
"""
«Burse» (slice AV20-06; plan docs/PLANS/PLAN_AV_BURSE.md §7, step 2 of §9): what the page reads and the import of an Excel file. Saving the operations (evidence,
payment, orders) and removing beneficiaries come later (steps 3 and 4 of §9). The tables are TZ_Burse* (sql/AV20_03_01_burse.sql).

    GET  /api/avacont/burse/context?idsubunitate=<n>&an=<yyyy>
         -> { subunitate: {idsubunitate, denumire, sursasector}, luni: [{idluna, an, luna, copii, operati, total}] }   (the months of the year, oldest first)
    GET  /api/avacont/burse/banci?idsubunitate=<n>&idluna=<n>
         -> { banci: [{idbanca, banca, idpartener, conventie, copii, operati, neoperati, total, total_neoperat}] }   (only the banks that have rows in the month)
    GET  /api/avacont/burse/beneficiari?idsubunitate=<n>&idluna=<n>&idbanca=<n>
         -> { beneficiari: [{idbursa, nrcrt, titular, copil, cnp, iban, suma, explicatie, operat, nrop}], total, total_neoperat }
    POST /api/avacont/burse/import
         { idsubunitate, an, luna, foi: [{foaie, idbanca | null, banca, idpartener | null, conventie, randuri: [{rand, nrcrt, copil, titular, cnp, iban, suma, explicatie}]}] }
         -> { idluna, luna_noua, an, luna, foi: [{foaie, idbanca, banca, noi, deja, zero, total_noi}], noi, deja, zero }
            or 400 { error, erori: [{foaie, rand, camp, valoare, motiv}] }: ONE wrong row stops the whole import, nothing is written (burse_import.py).

A row is «operat» when it has a row in TZ_BurseOper (an evidence or a payment operation); «nrop» is the lowest number of its orders (TZ_BurseOpuri), empty when none.
"""
import logging

from flask import g, request

from routes.auth.guard import require_session
from utils.database import get_kbot_connection

from ... import avacont_bp
from ...common import json_utf8
from ..operatii import NoteC
from ..operatii.op9 import OpEroare, _intreg
from . import burse_import

logger = logging.getLogger(__name__)

OPERAT = "EXISTS (SELECT 1 FROM TZ_BurseOper bo WHERE bo.IdBursa = c.IdBursa)"


def _luna_a_subunitatii(cursor, sid, id_luna):
    cursor.execute("SELECT IdLuna, An, Luna FROM TZ_BurseLuni WHERE IdLuna = %s AND IdSubunitate = %s", (id_luna, sid))
    luna = cursor.fetchone()
    if luna is None:
        raise OpEroare("Luna aleasă nu există în subunitate. Reîncărcați lista.", 404)
    return luna


def _num(valoare):
    return float(valoare or 0)


@avacont_bp.route("/api/avacont/burse/context", methods=["GET"])
@require_session
def get_burse_context():
    """The subunit and the months of the year with their counts."""
    db_name = g.session.db_name
    conn = None
    try:
        sid = _intreg(request.args.get("idsubunitate"), "idsubunitate")
        an = _intreg(request.args.get("an"), "an")
        conn = get_kbot_connection(db_name)
        cursor = conn.cursor(dictionary=True)
        sub = NoteC.subunitate_pentru(cursor, None, sid)
        cursor.execute("SELECT l.IdLuna, l.An, l.Luna, COUNT(c.IdBursa) AS Copii, COALESCE(SUM(CASE WHEN " + OPERAT + " THEN 1 ELSE 0 END), 0) AS Operati, "
                       "COALESCE(SUM(c.Suma), 0) AS Total FROM TZ_BurseLuni l LEFT JOIN TZ_BurseCopii c ON c.IdLuna = l.IdLuna "
                       "WHERE l.IdSubunitate = %s AND l.An = %s GROUP BY l.IdLuna, l.An, l.Luna ORDER BY l.Luna, l.IdLuna", (sid, an))
        luni = [{"idluna": r["IdLuna"], "an": r["An"], "luna": r["Luna"], "copii": int(r["Copii"]), "operati": int(r["Operati"]), "total": _num(r["Total"])}
                for r in cursor.fetchall()]
        return json_utf8({"subunitate": {"idsubunitate": sub["IdSubunitate"], "denumire": sub["Denumire"], "sursasector": sub["SursaSector"]}, "luni": luni}, 200)
    except (OpEroare, NoteC.NoteCEroare) as err:
        return json_utf8({"error": str(err)}, err.status)
    except Exception as err:
        logger.error("[avacont.burse] context %s: %s", db_name, err, exc_info=True)
        return json_utf8({"error": "Eroare la citirea burselor: %s" % err}, 500)
    finally:
        if conn is not None:
            conn.close()


@avacont_bp.route("/api/avacont/burse/banci", methods=["GET"])
@require_session
def get_burse_banci():
    """The banks that have rows in the month, with how many rows are operated and how much is left to operate."""
    db_name = g.session.db_name
    conn = None
    try:
        sid = _intreg(request.args.get("idsubunitate"), "idsubunitate")
        id_luna = _intreg(request.args.get("idluna"), "idluna")
        conn = get_kbot_connection(db_name)
        cursor = conn.cursor(dictionary=True)
        NoteC.subunitate_pentru(cursor, None, sid)
        _luna_a_subunitatii(cursor, sid, id_luna)
        cursor.execute("SELECT b.IdBanca, b.Banca, b.IdPartener, b.Conventie, COUNT(*) AS Copii, "
                       "COALESCE(SUM(CASE WHEN " + OPERAT + " THEN 1 ELSE 0 END), 0) AS Operati, COALESCE(SUM(c.Suma), 0) AS Total, "
                       "COALESCE(SUM(CASE WHEN " + OPERAT + " THEN 0 ELSE c.Suma END), 0) AS TotalNeoperat "
                       "FROM TZ_BurseCopii c JOIN TZ_BurseBanci b ON b.IdBanca = c.IdBanca WHERE c.IdLuna = %s "
                       "GROUP BY b.IdBanca, b.Banca, b.IdPartener, b.Conventie ORDER BY b.Banca, b.IdBanca", (id_luna,))
        banci = [{"idbanca": r["IdBanca"], "banca": r["Banca"], "idpartener": r["IdPartener"], "conventie": bool(r["Conventie"]), "copii": int(r["Copii"]),
                  "operati": int(r["Operati"]), "neoperati": int(r["Copii"]) - int(r["Operati"]), "total": _num(r["Total"]), "total_neoperat": _num(r["TotalNeoperat"])}
                 for r in cursor.fetchall()]
        return json_utf8({"banci": banci}, 200)
    except (OpEroare, NoteC.NoteCEroare) as err:
        return json_utf8({"error": str(err)}, err.status)
    except Exception as err:
        logger.error("[avacont.burse] banci %s: %s", db_name, err, exc_info=True)
        return json_utf8({"error": "Eroare la citirea băncilor de burse: %s" % err}, 500)
    finally:
        if conn is not None:
            conn.close()


@avacont_bp.route("/api/avacont/burse/beneficiari", methods=["GET"])
@require_session
def get_burse_beneficiari():
    """The rows of a bank in a month."""
    db_name = g.session.db_name
    conn = None
    try:
        sid = _intreg(request.args.get("idsubunitate"), "idsubunitate")
        id_luna = _intreg(request.args.get("idluna"), "idluna")
        id_banca = _intreg(request.args.get("idbanca"), "idbanca")
        conn = get_kbot_connection(db_name)
        cursor = conn.cursor(dictionary=True)
        NoteC.subunitate_pentru(cursor, None, sid)
        _luna_a_subunitatii(cursor, sid, id_luna)
        cursor.execute("SELECT c.IdBursa, c.NrCrt, c.NumeTitular, c.NumeCopil, c.CNP, c.ContIBAN, c.Suma, c.Explicatie, " + OPERAT + " AS Operat, "
                       "(SELECT MIN(p.NrOP) FROM TZ_BurseOpuri bp JOIN TZ_OPuri p ON p.IdOP = bp.IdOP WHERE bp.IdBursa = c.IdBursa) AS NrOP "
                       "FROM TZ_BurseCopii c WHERE c.IdLuna = %s AND c.IdBanca = %s ORDER BY c.NrCrt, c.IdBursa", (id_luna, id_banca))
        randuri = cursor.fetchall()
        beneficiari = [{"idbursa": r["IdBursa"], "nrcrt": r["NrCrt"], "titular": r["NumeTitular"] or "", "copil": r["NumeCopil"] or "", "cnp": r["CNP"] or "",
                        "iban": r["ContIBAN"] or "", "suma": _num(r["Suma"]), "explicatie": r["Explicatie"] or "", "operat": bool(r["Operat"]), "nrop": r["NrOP"]}
                       for r in randuri]
        return json_utf8({"beneficiari": beneficiari, "total": sum(b["suma"] for b in beneficiari),
                          "total_neoperat": sum(b["suma"] for b in beneficiari if not b["operat"])}, 200)
    except (OpEroare, NoteC.NoteCEroare) as err:
        return json_utf8({"error": str(err)}, err.status)
    except Exception as err:
        logger.error("[avacont.burse] beneficiari %s: %s", db_name, err, exc_info=True)
        return json_utf8({"error": "Eroare la citirea beneficiarilor de burse: %s" % err}, 500)
    finally:
        if conn is not None:
            conn.close()


def _citeste_import(corp):
    if not isinstance(corp, dict):
        raise OpEroare("Corp JSON lipsă sau nevalid.")
    luna = _intreg(corp.get("luna"), "luna")
    if not 1 <= luna <= 12:
        raise OpEroare("Luna trebuie să fie între 1 și 12.")
    foi = corp.get("foi")
    if not isinstance(foi, list):
        raise OpEroare("Câmpul «foi» nu este valid.")
    for foaie in foi:
        if isinstance(foaie, dict):
            foaie["idbanca"] = _intreg(foaie.get("idbanca"), "idbanca", obligatoriu=False)
            foaie["idpartener"] = _intreg(foaie.get("idpartener"), "idpartener", obligatoriu=False)
    return {"sid": _intreg(corp.get("idsubunitate"), "idsubunitate"), "an": _intreg(corp.get("an"), "an"), "luna": luna, "foi": foi}


@avacont_bp.route("/api/avacont/burse/import", methods=["POST"])
@require_session
def post_burse_import():
    """Imports the rows of an Excel file into a month: all of them or nothing (burse_import.py)."""
    db_name = g.session.db_name
    try:
        cerere = _citeste_import(request.get_json(silent=True))
        with NoteC.salvare(db_name) as conn:
            cursor = conn.cursor(dictionary=True)
            NoteC.subunitate_pentru(cursor, None, cerere["sid"])
            rezultat = burse_import.importa(cursor, cerere)
        return json_utf8(rezultat, 200)
    except burse_import.ImportEroare as err:
        corp = {"error": str(err)}
        if err.erori:
            corp["erori"] = err.erori
        return json_utf8(corp, err.status)
    except (OpEroare, NoteC.NoteCEroare) as err:
        return json_utf8({"error": str(err)}, err.status)
    except Exception as err:
        logger.error("[avacont.burse] import %s: %s", db_name, err, exc_info=True)
        return json_utf8({"error": "Eroare la importul burselor: %s" % err}, 500)
