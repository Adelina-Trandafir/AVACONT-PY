# routes/avacont/introducere_date/burse/burse.py
"""
«Burse» (slice AV20-06; plan docs/PLANS/PLAN_AV_BURSE.md §7, step 2 of §9): what the page reads and the import of an Excel file. Saving the operations (evidence,
payment, orders) and removing beneficiaries come later (steps 3 and 4 of §9). The tables are Burse_* (sql/AV20_03_01_burse.sql, names from sql/AV20_15_01_redenumire_burse.sql).

    GET  /api/avacont/burse/context?idsubunitate=<n>&an=<yyyy>
         -> { subunitate: {idsubunitate, denumire, sursasector}, luni: [{idluna, an, luna, copii, operati, total}] }   (the months of the year, oldest first)
    GET  /api/avacont/burse/banci?idsubunitate=<n>&idluna=<n>
         -> { banci: [{idbanca, banca, idpartener, conventie, copii, operati, neoperati, total, total_neoperat}] }   (only the banks that have rows in the month)
    GET  /api/avacont/burse/arbore?idsubunitate=<n>&an=<yyyy>                                       (slice AV20-12: what the tree of the page shows)
         -> { luni: [{idluna, an, luna, copii, operati, total, banci: [{idbanca, banca, idpartener, partener, conventie, copii, operati, neoperati, total, total_neoperat}]}] }
    GET  /api/avacont/burse/beneficiari?idsubunitate=<n>&idluna=<n>&idbanca=<n>                      (idbanca optional; without idluna: &an=<yyyy>, the whole year)
         -> { beneficiari: [{idbursa, idluna, an, luna, idbanca, banca, nrcrt, titular, copil, cnp, iban, suma, explicatie, operat, nrop}], total, total_neoperat }
    GET  /api/avacont/burse/operatii?idsubunitate=<n>&idluna=<n>&idbanca=<n>                         (slice AV20-12: what a bank was operated with)
         -> { operatii: [{idoper, tip: E | P, idsablon, idclsf, numarnc, data, numar, fel, valoare, explicatie, nrop_min, nrop_max, nrordine, idburse: [n]}] }
    GET  /api/avacont/burse/forme                                                                    (slice AV20-12: the names of the forms of education)
         -> { forme: { "<ClsfF>": "<name>" } }
    POST /api/avacont/burse/import
         { idsubunitate, an, luna, foi: [{foaie, idbanca | null, banca, idpartener | null, conventie, randuri: [{rand, nrcrt, copil, titular, cnp, iban, suma, explicatie}]}] }
         -> { idluna, luna_noua, an, luna, foi: [{foaie, idbanca, banca, noi, deja, zero, total_noi}], noi, deja, zero }
            or 400 { error, erori: [{foaie, rand, camp, valoare, motiv}] }: ONE wrong row stops the whole import, nothing is written (burse_import.py).

A row is «operat» when it has a row in Burse_Oper (an evidence or a payment operation); «nrop» is the lowest number of its orders (Burse_Opuri), empty when none.
"""
import logging

from flask import g, request

from routes.auth.guard import require_session
from utils.database import COMMON_DB, get_kbot_connection

from ... import avacont_bp
from ...common import json_utf8
from ..operatii import NoteC
from ..operatii.op9 import OpEroare, _intreg
from . import burse_import

logger = logging.getLogger(__name__)

OPERAT = "EXISTS (SELECT 1 FROM Burse_Oper bo WHERE bo.IdBursa = c.IdBursa)"


def _luna_a_subunitatii(cursor, sid, id_luna):
    cursor.execute("SELECT IdLuna, An, Luna FROM Burse_Luni WHERE IdLuna = %s AND IdSubunitate = %s", (id_luna, sid))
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
                       "COALESCE(SUM(c.Suma), 0) AS Total FROM Burse_Luni l LEFT JOIN Burse_Copii c ON c.IdLuna = l.IdLuna "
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
                       "FROM Burse_Copii c JOIN Burse_Banci b ON b.IdBanca = c.IdBanca WHERE c.IdLuna = %s "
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


@avacont_bp.route("/api/avacont/burse/arbore", methods=["GET"])
@require_session
def get_burse_arbore():
    """The months of the year, each with its banks, their counts and totals, and the partner associated with each bank (slice AV20-12)."""
    db_name = g.session.db_name
    conn = None
    try:
        sid = _intreg(request.args.get("idsubunitate"), "idsubunitate")
        an = _intreg(request.args.get("an"), "an")
        conn = get_kbot_connection(db_name)
        cursor = conn.cursor(dictionary=True)
        NoteC.subunitate_pentru(cursor, None, sid)
        cursor.execute("SELECT l.IdLuna, l.An, l.Luna, COUNT(c.IdBursa) AS Copii, COALESCE(SUM(CASE WHEN " + OPERAT + " THEN 1 ELSE 0 END), 0) AS Operati, "
                       "COALESCE(SUM(c.Suma), 0) AS Total FROM Burse_Luni l LEFT JOIN Burse_Copii c ON c.IdLuna = l.IdLuna "
                       "WHERE l.IdSubunitate = %s AND l.An = %s GROUP BY l.IdLuna, l.An, l.Luna ORDER BY l.Luna, l.IdLuna", (sid, an))
        luni = [{"idluna": r["IdLuna"], "an": r["An"], "luna": r["Luna"], "copii": int(r["Copii"]), "operati": int(r["Operati"]), "total": _num(r["Total"]), "banci": []}
                for r in cursor.fetchall()]
        pe_luna = {l["idluna"]: l for l in luni}
        cursor.execute("SELECT c.IdLuna, b.IdBanca, b.Banca, b.IdPartener, p.DenumirePartener, b.Conventie, COUNT(*) AS Copii, "
                       "COALESCE(SUM(CASE WHEN " + OPERAT + " THEN 1 ELSE 0 END), 0) AS Operati, COALESCE(SUM(c.Suma), 0) AS Total, "
                       "COALESCE(SUM(CASE WHEN " + OPERAT + " THEN 0 ELSE c.Suma END), 0) AS TotalNeoperat "
                       "FROM Burse_Copii c JOIN Burse_Luni l ON l.IdLuna = c.IdLuna JOIN Burse_Banci b ON b.IdBanca = c.IdBanca "
                       "LEFT JOIN Parteneri p ON p.IdPartener = b.IdPartener WHERE l.IdSubunitate = %s AND l.An = %s "
                       "GROUP BY c.IdLuna, b.IdBanca, b.Banca, b.IdPartener, p.DenumirePartener, b.Conventie ORDER BY b.Banca, b.IdBanca", (sid, an))
        for r in cursor.fetchall():
            luna = pe_luna.get(r["IdLuna"])
            if luna is None:
                continue
            luna["banci"].append({"idbanca": r["IdBanca"], "banca": r["Banca"], "idpartener": r["IdPartener"], "partener": r["DenumirePartener"] or "",
                                  "conventie": bool(r["Conventie"]), "copii": int(r["Copii"]), "operati": int(r["Operati"]), "neoperati": int(r["Copii"]) - int(r["Operati"]),
                                  "total": _num(r["Total"]), "total_neoperat": _num(r["TotalNeoperat"])})
        return json_utf8({"luni": luni}, 200)
    except (OpEroare, NoteC.NoteCEroare) as err:
        return json_utf8({"error": str(err)}, err.status)
    except Exception as err:
        logger.error("[avacont.burse] arbore %s: %s", db_name, err, exc_info=True)
        return json_utf8({"error": "Eroare la citirea burselor: %s" % err}, 500)
    finally:
        if conn is not None:
            conn.close()


@avacont_bp.route("/api/avacont/burse/operatii", methods=["GET"])
@require_session
def get_burse_operatii():
    """The evidence and payment operations a bank of a month was operated with: template, classification, note, document, value, orders and the rows each one covers (slice AV20-12)."""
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
        cursor.execute("SELECT bo.Tip, o.IdOper, o.IdSablon, o.IdClsf, o.Explicatie AS ExplicatieOper, n.NumarNC, d.NumarDocument, d.DataDocument, d.FelDocument, "
                       "(SELECT COALESCE(SUM(cr.Suma), 0) FROM TZ_Credit cr WHERE cr.IdOper = o.IdOper) AS Valoare, GROUP_CONCAT(DISTINCT bo.IdBursa ORDER BY bo.IdBursa) AS Burse "
                       "FROM Burse_Oper bo JOIN Burse_Copii c ON c.IdBursa = bo.IdBursa JOIN TZ_Oper o ON o.IdOper = bo.IdOper "
                       "JOIN TZ_Documente d ON d.IdDocument = o.IdDocument JOIN TZ_NoteC n ON n.IdNota = d.IdNota "
                       "WHERE c.IdLuna = %s AND c.IdBanca = %s GROUP BY bo.Tip, o.IdOper, o.IdSablon, o.IdClsf, o.Explicatie, n.NumarNC, d.NumarDocument, d.DataDocument, d.FelDocument "
                       "ORDER BY bo.Tip, d.DataDocument, o.IdOper", (id_luna, id_banca))
        randuri = cursor.fetchall()
        ordine = {}
        ids_plata = [r["IdOper"] for r in randuri if r["Tip"] == "P"]
        if ids_plata:
            cursor.execute("SELECT IdOper, MIN(NrOP) AS Minim, MAX(NrOP) AS Maxim, COUNT(*) AS N, MIN(Explicatie) AS Explicatie FROM TZ_OPuri WHERE IdOper IN (" +
                           ", ".join(["%s"] * len(ids_plata)) + ") GROUP BY IdOper", tuple(ids_plata))
            ordine = {r["IdOper"]: r for r in cursor.fetchall()}
        operatii = []
        for r in randuri:
            o = ordine.get(r["IdOper"])
            operatii.append({"idoper": r["IdOper"], "tip": r["Tip"], "idsablon": r["IdSablon"], "idclsf": r["IdClsf"], "numarnc": r["NumarNC"], "data": r["DataDocument"].isoformat() if r["DataDocument"] else None,
                             "numar": r["NumarDocument"] or "", "fel": r["FelDocument"] or "", "valoare": _num(r["Valoare"]), "explicatie": (o["Explicatie"] if o else r["ExplicatieOper"]) or "",
                             "nrop_min": o["Minim"] if o else None, "nrop_max": o["Maxim"] if o else None, "nrordine": int(o["N"]) if o else 0,
                             "idburse": [int(x) for x in str(r["Burse"] or "").split(",") if x]})
        return json_utf8({"operatii": operatii}, 200)
    except (OpEroare, NoteC.NoteCEroare) as err:
        return json_utf8({"error": str(err)}, err.status)
    except Exception as err:
        logger.error("[avacont.burse] operatii %s: %s", db_name, err, exc_info=True)
        return json_utf8({"error": "Eroare la citirea operațiilor burselor: %s" % err}, 500)
    finally:
        if conn is not None:
            conn.close()


@avacont_bp.route("/api/avacont/burse/forme", methods=["GET"])
@require_session
def get_burse_forme():
    """The names of the forms of education (ClsfF), to group the classifications of the page."""
    db_name = g.session.db_name
    conn = None
    try:
        conn = get_kbot_connection(db_name)
        cursor = conn.cursor(dictionary=True)
        cursor.execute("SELECT ClsfF, MAX(Denumire) AS Denumire FROM " + COMMON_DB + ".DefaClsfF WHERE ClsfF IS NOT NULL AND ClsfF <> '' GROUP BY ClsfF")
        return json_utf8({"forme": {str(r["ClsfF"]).strip(): str(r["Denumire"] or "").strip() for r in cursor.fetchall()}}, 200)
    except Exception as err:
        logger.error("[avacont.burse] forme %s: %s", db_name, err, exc_info=True)
        return json_utf8({"error": "Eroare la citirea formelor de învățământ: %s" % err}, 500)
    finally:
        if conn is not None:
            conn.close()


@avacont_bp.route("/api/avacont/burse/beneficiari", methods=["GET"])
@require_session
def get_burse_beneficiari():
    """The rows of a bank in a month; without the bank, of the whole month; without the month, of the whole year (slice AV20-12)."""
    db_name = g.session.db_name
    conn = None
    try:
        sid = _intreg(request.args.get("idsubunitate"), "idsubunitate")
        id_luna = _intreg(request.args.get("idluna"), "idluna", obligatoriu=False)
        id_banca = _intreg(request.args.get("idbanca"), "idbanca", obligatoriu=False)
        conn = get_kbot_connection(db_name)
        cursor = conn.cursor(dictionary=True)
        NoteC.subunitate_pentru(cursor, None, sid)
        if id_luna is None:
            if id_banca is not None:
                raise OpEroare("O bancă se alege împreună cu luna.")
            conditie, parametri = "l.IdSubunitate = %s AND l.An = %s", (sid, _intreg(request.args.get("an"), "an"))
        else:
            _luna_a_subunitatii(cursor, sid, id_luna)
            conditie, parametri = "c.IdLuna = %s", (id_luna,)
            if id_banca is not None:
                conditie += " AND c.IdBanca = %s"
                parametri += (id_banca,)
        cursor.execute("SELECT c.IdBursa, c.IdLuna, l.An, l.Luna, c.IdBanca, b.Banca, c.NrCrt, c.NumeTitular, c.NumeCopil, c.CNP, c.ContIBAN, c.Suma, c.Explicatie, " + OPERAT + " AS Operat, "
                       "(SELECT MIN(p.NrOP) FROM Burse_Opuri bp JOIN TZ_OPuri p ON p.IdOP = bp.IdOP WHERE bp.IdBursa = c.IdBursa) AS NrOP "
                       "FROM Burse_Copii c JOIN Burse_Luni l ON l.IdLuna = c.IdLuna JOIN Burse_Banci b ON b.IdBanca = c.IdBanca WHERE " + conditie +
                       " ORDER BY l.Luna, b.Banca, c.NrCrt, c.IdBursa", parametri)
        beneficiari = [{"idbursa": r["IdBursa"], "idluna": r["IdLuna"], "an": r["An"], "luna": r["Luna"], "idbanca": r["IdBanca"], "banca": r["Banca"] or "", "nrcrt": r["NrCrt"],
                        "titular": r["NumeTitular"] or "", "copil": r["NumeCopil"] or "", "cnp": r["CNP"] or "", "iban": r["ContIBAN"] or "", "suma": _num(r["Suma"]),
                        "explicatie": r["Explicatie"] or "", "operat": bool(r["Operat"]), "nrop": r["NrOP"]} for r in cursor.fetchall()]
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
