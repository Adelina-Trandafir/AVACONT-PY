# routes/avacont/introducere_date/operatii/opuri.py
"""
«Ordine de plata» - OP Cod Bare (slice AV02-10; the Access forms OPuri and OPuri_sub): the READING side. The list of the orders of a subunit and year, and one
order with the invoices it pays and the invoices that are still open for its beneficiary.

    GET /api/avacont/opuri/lista?idsubunitate=<n>&an=<yyyy>
        -> { opuri: [{idop, nrop, dataop, idpartener, denpartener, valoare, tip, idopme, blocat}], numarop: n }
           tip (slice OP01-01) = kind of beneficiary: F suppliers, B scholarships (read from TZ_OPuri.Tip; an old order with no Tip stored is B when it sits in Burse_Opuri, else F), S salaries, T transport.
           numarop = the PROVISIONAL number of the next order (the real one is given by the save).
    GET /api/avacont/opuri/<idop>?idsubunitate=<n>&an=<yyyy>
        -> { idop, idoper, idopme, nrop, dataop, valoare, explicatie, documente, idpartener, denpartener, cfpartener, contbeneficiar, bbic,
             denunitate, cfunitate, contunitate, pbic, codangajament, codindicator, codprogram, blocat, motiv,
             asociate: [{idalocare, idoper, numar, data, valoare, platit, limita, anterior}],
             neasociate: { curent: [invoice], anterior: [invoice] } }
           invoice = { idoper, numar, data, fel, valoare, platit, rest }; only the ones with a rest, as in «Facturi si plati».
           bancaplatitor / bancabeneficiar (slice OP01-01) = the bank of each IBAN, see _banca_dupa_iban.
    GET /api/avacont/opuri/banca?iban=<iban>  -> { banca, fara_coduribic }   the bank of one IBAN, for the account the operator chooses (slice OP01-01)

An order with no accounting operation (ME01-46) has idoper null: every read leaves the operation out with a LEFT JOIN, never an INNER one.
The order belongs to the subunit asked for: an order of another subunit is not found.
"""
import logging
from datetime import datetime

from flask import g, request

from routes.auth.guard import require_session
from utils.database import get_kbot_connection
from utils.iban_trezorerie import iban_trezorerie
from utils.unitati_proiect import not_project

from ... import avacont_bp
from ...common import json_utf8
from . import NoteC
from .facturi_plati import _facturi_deschise, _lista, _suma
from .NoteC_opuri import sursa_cont
from .op9 import OpEroare, _data, _intreg, _iso

logger = logging.getLogger(__name__)


@avacont_bp.route("/api/avacont/opuri/lista", methods=["GET"])
@require_session
def get_opuri_lista():
    """The orders of the subunit whose date is in the year, newest number first; each one says whether it is locked (in an OPME or confirmed by a statement)."""
    db_name = g.session.db_name
    conn = None
    try:
        sid = _intreg(request.args.get("idsubunitate"), "idsubunitate")
        an = _intreg(request.args.get("an"), "an")
        conn = get_kbot_connection(db_name)
        cursor = conn.cursor(dictionary=True)
        NoteC.subunitate_pentru(cursor, None, sid)
        # the same lock rule as NoteC.motiv_blocare, for the whole list in one read: an OPME, or a statement line that carries the id of the order
        cursor.execute(
            "SELECT o.IdOP, o.NrOP, o.DataOP, o.IdPartener, o.DenPartener, o.Valoare, o.IdOPME, "
            "COALESCE(o.Tip, IF(EXISTS (SELECT 1 FROM Burse_Opuri b WHERE b.IdOP = o.IdOP), 'B', 'F')) AS Tip, "
            "EXISTS (SELECT 1 FROM FX_Extrase e WHERE e.IDOP = COALESCE(o.IdOPAccess, o.IdOP)) AS InExtras "
            "FROM TZ_OPuri o WHERE o.IdSubunitate = %s AND YEAR(o.DataOP) = %s ORDER BY o.NrOP DESC, o.IdOP DESC", (sid, an))
        # slice OP01-01: idpartener lets the page group the orders by supplier
        opuri = [{"idop": r["IdOP"], "nrop": r["NrOP"], "dataop": _iso(r["DataOP"]), "idpartener": r["IdPartener"], "denpartener": r["DenPartener"] or "",
                  "valoare": float(r["Valoare"]), "tip": r["Tip"] or "F", "idopme": r["IdOPME"], "blocat": r["IdOPME"] is not None or bool(r["InExtras"])} for r in cursor.fetchall()]
        return json_utf8({"opuri": opuri, "numarop": NoteC.numar_op_urmator(cursor, sid)}, 200)
    except (OpEroare, NoteC.NoteCEroare, NoteC.PlatiEroare) as err:
        return json_utf8({"error": str(err)}, err.status)
    except Exception as err:
        logger.error("[avacont.opuri] lista %s: %s", db_name, err, exc_info=True)
        return json_utf8({"error": "Eroare la citirea ordinelor de plată: %s" % err}, 500)
    finally:
        if conn is not None:
            conn.close()


@avacont_bp.route("/api/avacont/opuri/<int:id_op>", methods=["GET"])
@require_session
def get_opuri_detalii(id_op):
    """One order, the invoices it pays («asociate») and the open invoices of its beneficiary that it does not pay («neasociate»)."""
    db_name = g.session.db_name
    conn = None
    try:
        sid = _intreg(request.args.get("idsubunitate"), "idsubunitate")
        an = _intreg(request.args.get("an"), "an")
        conn = get_kbot_connection(db_name)
        cursor = conn.cursor(dictionary=True)
        NoteC.subunitate_pentru(cursor, None, sid)
        cursor.execute("SELECT * FROM TZ_OPuri WHERE IdOP = %s AND IdSubunitate = %s", (id_op, sid))
        o = cursor.fetchone()
        if o is None:
            raise NoteC.PlatiEroare("Ordinul de plată nu a fost găsit în subunitatea aleasă.", "OP_INEXISTENT", 404)
        motiv = NoteC.motiv_blocare(cursor, id_op)
        # IdEvidentiere NULL + IdEvidentiereAnterior set = an invoice evidenced in the previous year (kept as the Access number until the port of 2027)
        cursor.execute(
            "SELECT IdAlocare, IdEvidentiere, IdEvidentiereAnterior, NumarDocument, DataDocument, ValoareFactura, Platit FROM TZ_PlatiFacturi WHERE IdOP = %s "
            "ORDER BY DataDocument, NumarDocument, IdAlocare", (id_op,))
        randuri = cursor.fetchall()
        # limita = what this order may pay on the invoice at most: what is left to pay on the evidence plus what this order paid already
        ids_ev = [a["IdEvidentiere"] for a in randuri if a["IdEvidentiere"] is not None]
        valori = NoteC.valori_pe_operatii(cursor, ids_ev, o["IdPartener"]) if ids_ev and o["IdPartener"] is not None else {}
        asociate = [{"idalocare": a["IdAlocare"], "idoper": a["IdEvidentiere"], "numar": a["NumarDocument"] or "", "data": _iso(a["DataDocument"]),
                     "valoare": float(a["ValoareFactura"]), "platit": float(a["Platit"]),
                     "limita": float(valori[a["IdEvidentiere"]][2] + a["Platit"]) if a["IdEvidentiere"] in valori else float(a["Platit"]),
                     "anterior": a["IdEvidentiere"] is None and a["IdEvidentiereAnterior"] is not None} for a in randuri]
        neasociate = {"curent": [], "anterior": []}
        if o["IdPartener"] is not None:
            platite = {a["idoper"] for a in asociate if a["idoper"] is not None}
            for cheie, anul in (("curent", an), ("anterior", an - 1)):
                neasociate[cheie] = [f for f in _facturi_deschise(cursor, sid, anul, o["IdPartener"]) if f["idoper"] not in platite]
        banca_platitor, _lipsa_p = _banca_dupa_iban(cursor, o["ContUnitate"])
        banca_beneficiar, _lipsa_b = _banca_dupa_iban(cursor, o["ContBeneficiar"])
        return json_utf8({
            "bancaplatitor": banca_platitor, "bancabeneficiar": banca_beneficiar,
            "idop": o["IdOP"], "idoper": o["IdOper"], "idopme": o["IdOPME"], "nrop": o["NrOP"], "dataop": _iso(o["DataOP"]), "valoare": float(o["Valoare"]),
            "explicatie": o["Explicatie"] or "", "documente": o["Documente"] or "", "idpartener": o["IdPartener"], "denpartener": o["DenPartener"] or "",
            "cfpartener": o["CFPartener"] or "", "contbeneficiar": o["ContBeneficiar"] or "", "bbic": o["bBIC"] or "", "denunitate": o["DenUnitate"] or "",
            "cfunitate": o["CFUnitate"] or "", "contunitate": o["ContUnitate"] or "", "pbic": o["pBIC"] or "", "codangajament": o["CodAngajament"] or "",
            "codindicator": o["CodIndicator"] or "", "codprogram": o["CodProgram"] or "", "blocat": motiv is not None, "motiv": motiv or "",
            "asociate": asociate, "neasociate": neasociate}, 200)
    except (OpEroare, NoteC.NoteCEroare, NoteC.PlatiEroare) as err:
        return json_utf8({"error": str(err)}, err.status)
    except Exception as err:
        logger.error("[avacont.opuri] detalii %s: %s", db_name, err, exc_info=True)
        return json_utf8({"error": "Eroare la citirea ordinului de plată: %s" % err}, 500)
    finally:
        if conn is not None:
            conn.close()


# ---------------------------------------------------------------------------------------------
# writing (slice AV02-14): the rules are in NoteC_opuri.py
# ---------------------------------------------------------------------------------------------
def _citeste_cerere(corp, id_op):
    """The body of POST / PUT /api/avacont/opuri[/<idop>]:
    { idsubunitate, an, idpartener, dataop, explicatie, codprogram?, idcont?, idclsf?, idleg?, valoare?, numarop?, confirmari?: [code],
      alocari: [{idoper, platit}] }   (valoare only counts when there is no allocation)"""
    if not isinstance(corp, dict):
        raise OpEroare("Corp JSON lipsă sau nevalid.")
    alocari = {}
    for a in _lista(corp, "alocari"):
        if not isinstance(a, dict):
            raise OpEroare("O alocare nu este validă.")
        id_oper = _intreg(a.get("idoper"), "idoper")
        if id_oper in alocari:
            raise OpEroare("Aceeași factură apare de două ori.")
        alocari[id_oper] = _suma(a.get("platit") or 0, str(id_oper))
    valoare = _suma(corp.get("valoare"), "valoare") if corp.get("valoare") not in (None, "") else None
    return {"sid": _intreg(corp.get("idsubunitate"), "idsubunitate"), "an": _intreg(corp.get("an"), "an"), "id_op": id_op,
            "id_partener": _intreg(corp.get("idpartener"), "idpartener"), "data_op": _data(corp.get("dataop"), "dataop"),
            "explicatie": str(corp.get("explicatie") or ""), "cod_program": (str(corp.get("codprogram") or "").strip() or None)
            , "id_cont": _intreg(corp.get("idcont"), "idcont", obligatoriu=False), "id_clsf": _intreg(corp.get("idclsf"), "idclsf", obligatoriu=False),
            "valoare": valoare, "numar_op": _intreg(corp.get("numarop"), "numarop", obligatoriu=False),
            "id_leg": _intreg(corp.get("idleg"), "idleg", obligatoriu=False),   # slice OP01-01: the angajament code chosen among the partner's
            "confirmari": [str(x) for x in _lista(corp, "confirmari")], "alocari": alocari}


def _salveaza(id_op):
    db_name = g.session.db_name
    user = g.session.username
    try:
        c = _citeste_cerere(request.get_json(silent=True), id_op)
        with NoteC.salvare(db_name) as conn:
            rezultat = NoteC.salveaza_op(conn.cursor(dictionary=True), db_name, user, c)
        logger.info("[avacont.opuri] %s: OP %s salvat (%s)", db_name, rezultat["nrop"], "nou" if id_op is None else "modificat")
        return json_utf8(rezultat, 200)
    except NoteC.NoteCEroare as err:
        return json_utf8(err.corp(), err.status)   # reason CONFIRMARE + the code = a warning the page asks Da / Nu
    except (OpEroare, NoteC.PlatiEroare) as err:
        return json_utf8({"error": str(err)}, err.status)
    except Exception as err:
        logger.error("[avacont.opuri] salvare %s: %s", db_name, err, exc_info=True)
        return json_utf8({"error": "Eroare la salvarea ordinului de plată: %s" % err}, 500)


@avacont_bp.route("/api/avacont/opuri", methods=["POST"])
@require_session
def post_opuri():
    """Adds an order (no payment operation) with the invoices ticked on it."""
    return _salveaza(None)


@avacont_bp.route("/api/avacont/opuri/<int:id_op>", methods=["PUT"])
@require_session
def put_opuri(id_op):
    """Modifies an unlocked order; the payment operation of the order moves with it."""
    return _salveaza(id_op)


@avacont_bp.route("/api/avacont/opuri/<int:id_op>", methods=["DELETE"])
@require_session
def delete_opuri(id_op):
    """Deletes an unlocked order (the row of the order; see NoteC_opuri.sterge_op)."""
    db_name = g.session.db_name
    try:
        sid = _intreg(request.args.get("idsubunitate"), "idsubunitate")
        an = _intreg(request.args.get("an"), "an")
        with NoteC.salvare(db_name) as conn:
            numar = NoteC.sterge_op(conn.cursor(dictionary=True), id_op, sid, an)
        return json_utf8({"idop": id_op, "nrop": numar}, 200)
    except NoteC.NoteCEroare as err:
        return json_utf8(err.corp(), err.status)
    except (OpEroare, NoteC.PlatiEroare) as err:
        return json_utf8({"error": str(err)}, err.status)
    except Exception as err:
        logger.error("[avacont.opuri] stergere %s: %s", db_name, err, exc_info=True)
        return json_utf8({"error": "Eroare la ștergerea ordinului de plată: %s" % err}, 500)


@avacont_bp.route("/api/avacont/opuri/clasificatii", methods=["GET"])
@require_session
def get_opuri_clasificatii():
    """The classifications of the subunit's source with the treasury IBAN of the payer each one gives (the Access list of the payer's accounts, CreeazaConturiIBAN).
    -> { fara_sursacont: bool, clasificatii: [{idclsf, clsf, denumire, iban}] }   (iban is empty while the subunit has no SursaCont)"""
    db_name = g.session.db_name
    conn = None
    try:
        sid = _intreg(request.args.get("idsubunitate"), "idsubunitate")
        conn = get_kbot_connection(db_name)
        cursor = conn.cursor(dictionary=True)
        sub = NoteC.subunitate_pentru(cursor, None, sid)
        sursa = sursa_cont(cursor, sid)
        cursor.execute("SELECT IDClsf, Clsf, Denumire, Capitol, Subcapitol, Articol, Alineat FROM Clasificatii WHERE SS = %s AND " + not_project("Clasificatii.IdUnitate") + " ORDER BY Clsf", (sub["SursaSector"],))
        out = []
        for r in cursor.fetchall():
            out.append({"idclsf": r["IDClsf"], "clsf": r["Clsf"] or "", "denumire": r["Denumire"] or "",
                        "iban": iban_trezorerie(sursa, r["Capitol"], r["Subcapitol"], r["Articol"], r["Alineat"]) if sursa else ""})
        return json_utf8({"fara_sursacont": sursa is None, "clasificatii": out}, 200)
    except (OpEroare, NoteC.NoteCEroare, NoteC.PlatiEroare) as err:
        return json_utf8({"error": str(err)}, err.status)
    except Exception as err:
        logger.error("[avacont.opuri] clasificatii %s: %s", db_name, err, exc_info=True)
        return json_utf8({"error": "Eroare la citirea clasificațiilor: %s" % err}, 500)
    finally:
        if conn is not None:
            conn.close()


# ---------------------------------------------------------------------------------------------
# printing (slice AV02-15): the data of the PDF «Ordin de plata» (the Access report rptOP2)
# ---------------------------------------------------------------------------------------------
def _banca_dupa_iban(cursor, iban):
    """(bank, True when the table CoduriBIC is missing). The bank of an IBAN (slice OP01-01): a treasury IBAN (characters 5-8 = TREZ) takes it from
    AVACONT_COMUN.CoduriBIC by the treasury unit (characters 9-11); any other IBAN from AVACONT_COMUN.BIC by the bank code (characters 5-8).
    Empty when the IBAN is empty or the code is not in the table."""
    iban = (iban or "").replace(" ", "").upper()
    if len(iban) < 8:
        return "", False
    if iban[4:8] == "TREZ":
        try:
            cursor.execute("SELECT Banca FROM AVACONT_COMUN.CoduriBIC WHERE Cod = %s", (iban[8:11],))
            rand = cursor.fetchone()
            return ((rand["Banca"] if rand else "") or "").strip(), False
        except Exception:   # the table comes with the script AV02_15; until it is loaded the field stays empty
            logger.warning("[avacont.opuri] tabelul CoduriBIC lipseste", exc_info=True)
            return "", True
    cursor.execute("SELECT Banca FROM AVACONT_COMUN.BIC WHERE Cod = %s", (iban[4:8],))
    rand = cursor.fetchone()
    return ((rand["Banca"] if rand else "") or "").strip(), False


@avacont_bp.route("/api/avacont/opuri/banca", methods=["GET"])
@require_session
def get_opuri_banca():
    """The bank of the IBAN the operator chose (the account of the beneficiary, or the account made from the classification for the payer).
    -> { banca, fara_coduribic }"""
    db_name = g.session.db_name
    conn = None
    try:
        conn = get_kbot_connection(db_name)
        cursor = conn.cursor(dictionary=True)
        banca, lipsa = _banca_dupa_iban(cursor, request.args.get("iban"))
        return json_utf8({"banca": banca, "fara_coduribic": lipsa}, 200)
    except Exception as err:
        logger.error("[avacont.opuri] banca %s: %s", db_name, err, exc_info=True)
        return json_utf8({"error": "Eroare la citirea băncii: %s" % err}, 500)
    finally:
        if conn is not None:
            conn.close()


def _banci_op(cursor, op):
    """(bBIC, bank of the payer, bank of the beneficiary, True when the table CoduriBIC is missing). As the Access report: the payer's bank is the one of the
    BIC of the order (the old table CDB, upper case); the beneficiary's is the treasury unit of the digits 9-11 of the IBAN when it is a treasury IBAN
    (table CoduriBIC), else the bank of its BIC."""
    cursor.execute("SELECT Cod, SWIFT, Banca FROM AVACONT_COMUN.BIC")
    dupa_cod, dupa_swift = {}, {}
    for r in cursor.fetchall():
        dupa_cod[(r["Cod"] or "").upper()] = r
        if r["SWIFT"]:
            dupa_swift[r["SWIFT"].strip().upper()] = r
    iban = (op["ContBeneficiar"] or "").replace(" ", "").upper()
    bbic = (op["bBIC"] or "").strip() or ((dupa_cod.get(iban[4:8]) or {}).get("SWIFT") or "").strip()
    banca_platitor = ((dupa_swift.get((op["pBIC"] or "").strip().upper()) or {}).get("Banca") or "").strip().upper()
    lipsa = False
    if iban[4:8] == "TREZ":
        try:
            cursor.execute("SELECT Banca FROM AVACONT_COMUN.CoduriBIC WHERE Cod = %s", (iban[8:11],))
            rand = cursor.fetchone()
            banca_beneficiar = (rand["Banca"] if rand else "") or ""
        except Exception:   # the table comes with the script AV02_15; until it is loaded the field stays empty and the caller says so
            logger.warning("[avacont.opuri] tabelul CoduriBIC lipseste", exc_info=True)
            banca_beneficiar, lipsa = "", True
    else:
        banca_beneficiar = ((dupa_swift.get(bbic.upper()) or {}).get("Banca") or "").strip().upper()
    return bbic, banca_platitor, banca_beneficiar, lipsa


@avacont_bp.route("/api/avacont/opuri/<int:id_op>/tiparire", methods=["GET"])
@require_session
def get_opuri_tiparire(id_op):
    """Everything the PDF «Ordin de plata» prints for one order. The bar code and the drawing are made by the client.
    -> { nrop, valoare, dataop, explicatie, denunitate, cfunitate, adresa, contunitate, pbic, bancaplatitor, denpartener, cfpartener, contbeneficiar, bbic,
         bancabeneficiar, codangajament, codindicator, codprogram, fara_coduribic }"""
    db_name = g.session.db_name
    conn = None
    try:
        sid = _intreg(request.args.get("idsubunitate"), "idsubunitate")
        conn = get_kbot_connection(db_name)
        cursor = conn.cursor(dictionary=True)
        NoteC.subunitate_pentru(cursor, None, sid)
        cursor.execute("SELECT * FROM TZ_OPuri WHERE IdOP = %s AND IdSubunitate = %s", (id_op, sid))
        o = cursor.fetchone()
        if o is None:
            raise NoteC.PlatiEroare("Ordinul de plată nu a fost găsit în subunitatea aleasă.", "OP_INEXISTENT", 404)
        cursor.execute("SELECT Adresa FROM AVACONT_COMUN.Unitati_Date WHERE DC = %s", (db_name,))
        unit = cursor.fetchone()
        bbic, banca_platitor, banca_beneficiar, lipsa = _banci_op(cursor, o)
        return json_utf8({
            "nrop": o["NrOP"], "valoare": float(o["Valoare"]), "dataop": _iso(o["DataOP"]), "explicatie": o["Explicatie"] or "",
            "denunitate": o["DenUnitate"] or "", "cfunitate": o["CFUnitate"] or "", "adresa": ((unit or {}).get("Adresa") or "").strip(),
            "contunitate": o["ContUnitate"] or "", "pbic": (o["pBIC"] or "").strip(), "bancaplatitor": banca_platitor,
            "denpartener": o["DenPartener"] or "", "cfpartener": o["CFPartener"] or "", "contbeneficiar": o["ContBeneficiar"] or "", "bbic": bbic,
            "bancabeneficiar": banca_beneficiar, "codangajament": o["CodAngajament"] or "", "codindicator": o["CodIndicator"] or "",
            "codprogram": o["CodProgram"] or "", "fara_coduribic": lipsa}, 200)
    except (OpEroare, NoteC.NoteCEroare, NoteC.PlatiEroare) as err:
        return json_utf8({"error": str(err)}, err.status)
    except Exception as err:
        logger.error("[avacont.opuri] tiparire %s: %s", db_name, err, exc_info=True)
        return json_utf8({"error": "Eroare la citirea datelor ordinului de plată: %s" % err}, 500)
    finally:
        if conn is not None:
            conn.close()
