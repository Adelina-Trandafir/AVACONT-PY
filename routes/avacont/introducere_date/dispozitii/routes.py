# routes/avacont/introducere_date/dispozitii/routes.py
"""
The budget credit orders of the unit database (slice DISP-04; tables TZ_Disp_Capitol / TZ_Disp_Titlu / TZ_Disp_Articol of DISP-01; the Access form Disp2020).

    GET    /api/avacont/dispozitii/context?idsubunitate=n
        -> 200 { "subunitate": {idsubunitate, denumire, ccb}, "capitole": [..], "titluri": [{titlu, denumire}],
                 "clasificatii": [{idclsf, clsf, capitol, titlu, denumire}] }
    GET    /api/avacont/dispozitii?idsubunitate=n[&an=y]
        -> 200 { "dispozitii": [{iddisp, numar, data, cap, ccb, suma, titluri, legate}] }
    GET    /api/avacont/dispozitii/<iddisp>
        -> 200 { "dispozitie": {iddisp, idsubunitate, numar, data, cap, ccb, "titluri": [{idtitlu, titlu, denumire, suma, explicatie,
                 "extras": {idfxe, nrdoc, data, suma} | null, "linii": [{idlinie, idclsf, clsf, denumire, valoare, explicatie}]}]} }
    POST   /api/avacont/dispozitii/salveaza  {iddisp | null, idsubunitate, numar, data, cap,
                 "titluri": [{idtitlu | null, titlu, explicatie, "linii": [{idlinie | null, idclsf, valoare, explicatie}]}]}
        -> 200 { "iddisp": n, "legare": {legate, de_confirmat, nepotrivite, fara_dispozitie} }   (the waiting lines of the saved order are linked)
    DELETE /api/avacont/dispozitii/<iddisp>                       -> 200 { "sters": n }
    GET    /api/avacont/dispozitii/extrase                        -> 200 the unlinked «DB» lines, sorted (nothing written)
    POST   /api/avacont/dispozitii/extrase/verifica               -> 200 the same, after linking the ones that fit exactly
    POST   /api/avacont/dispozitii/extrase/leaga    {idtitlu, idfxe}   -> 200 { "legat": true }   (the operator accepted another date)
    POST   /api/avacont/dispozitii/extrase/dezleaga {idtitlu}          -> 200 { "dezlegat": true }

A database without the tables (not synchronised, or without subunits) answers the two "extrase" reads with {"activ": false}; the others with 409.
Every write is one transaction.
"""
import logging

import mysql.connector
from mysql.connector import errorcode
from flask import g, request

from routes.auth.guard import require_session
from utils.database import get_kbot_connection

from ... import avacont_bp
from ...common import json_utf8, rollback
from . import extrase, reguli, salvare
from .reguli import DispEroare

logger = logging.getLogger(__name__)

_BAZA = "/api/avacont/dispozitii"
_FARA_TABELE = (errorcode.ER_NO_SUCH_TABLE, errorcode.ER_BAD_FIELD_ERROR)


def _raspunde(actiune: str, lucru, scrie: bool = False, fara_tabele=None):
    """Runs `lucru(cursor)` on the unit database and answers. With `scrie`, in one transaction committed only on success."""
    db_name = g.session.db_name
    conn = None
    try:
        conn = get_kbot_connection(db_name)
        if scrie:
            conn.autocommit = False
        cursor = conn.cursor(dictionary=True, buffered=True)
        if scrie and not conn.in_transaction:
            conn.start_transaction()
        raspuns = lucru(cursor)
        if scrie:
            conn.commit()
        return json_utf8(raspuns, 200)
    except DispEroare as err:
        rollback(conn)
        return json_utf8({"error": str(err)}, err.status)
    except mysql.connector.Error as err:
        rollback(conn)
        if err.errno in _FARA_TABELE and fara_tabele is not None:
            logger.warning("[avacont.dispozitii] %s %s: baza nu are tabelele dispozitiilor (%s)", actiune, db_name, err)
            return json_utf8(fara_tabele, 200)
        if err.errno == errorcode.ER_NO_SUCH_TABLE:
            return json_utf8({"error": "Baza nu are tabelele dispozițiilor bugetare (schema nu este sincronizată)."}, 409)
        if err.errno == errorcode.ER_DUP_ENTRY:
            return json_utf8({"error": "Linia de extras este deja legată de alt titlu."}, 409)
        logger.error("[avacont.dispozitii] %s %s: %s", actiune, db_name, err, exc_info=True)
        return json_utf8({"error": f"Eroare la {actiune}: {err}"}, 500)
    except Exception as err:
        rollback(conn)
        logger.error("[avacont.dispozitii] %s %s: %s", actiune, db_name, err, exc_info=True)
        return json_utf8({"error": f"Eroare la {actiune}: {err}"}, 500)
    finally:
        if conn is not None:
            conn.close()


@avacont_bp.route(_BAZA + "/context", methods=["GET"])
@require_session
def get_dispozitii_context():
    def lucru(cursor):
        subs = reguli.subunitati(cursor)
        sub = reguli.subunitate(subs, reguli.intreg(request.args.get("idsubunitate"), "idsubunitate"))
        clsf = reguli.clasificatii(cursor, reguli.unitati_clasificatii(subs, sub), sub["SursaSector"])
        nume = reguli.nume_titluri(cursor)
        return {"subunitate": {"idsubunitate": int(sub["IdSubunitate"]), "denumire": sub["Denumire"], "ccb": sub["SursaSector"]},
                "capitole": sorted({c["Capitol"] for c in clsf.values()}),
                "titluri": [{"titlu": t, "denumire": d} for t, d in nume.items() if t != reguli.TITLU_EXCLUS],
                "clasificatii": [{"idclsf": i, "clsf": c["Clsf"], "capitol": c["Capitol"], "titlu": c["Titlu"], "denumire": c["Denumire"] or ""}
                                 for i, c in clsf.items()]}
    return _raspunde("citirea datelor pentru dispoziții", lucru)


@avacont_bp.route(_BAZA, methods=["GET"])
@require_session
def get_dispozitii():
    def lucru(cursor):
        id_sub = reguli.intreg(request.args.get("idsubunitate"), "idsubunitate")
        an = reguli.intreg(request.args.get("an"), "an", False)
        sql = ("SELECT d.IdDisp, d.Numar, d.Data, d.Cap, d.CCB, COALESCE(SUM(t.Suma), 0) AS Suma, COUNT(t.IDDispTitlu) AS Titluri, "
               "       COUNT(t.IDFXE) AS Legate "
               "  FROM TZ_Disp_Capitol d LEFT JOIN TZ_Disp_Titlu t ON t.IDDisp = d.IdDisp "
               " WHERE d.IdSubunitate = %s " + ("AND YEAR(d.Data) = %s " if an else "") +
               " GROUP BY d.IdDisp, d.Numar, d.Data, d.Cap, d.CCB ORDER BY d.Data, d.IdDisp")
        cursor.execute(sql, (id_sub, an) if an else (id_sub,))
        return {"dispozitii": [{"iddisp": int(r["IdDisp"]), "numar": r["Numar"], "data": reguli.iso(r["Data"]), "cap": r["Cap"], "ccb": r["CCB"],
                                "suma": float(r["Suma"]), "titluri": int(r["Titluri"]), "legate": int(r["Legate"])}
                               for r in cursor.fetchall()]}
    return _raspunde("citirea dispozițiilor bugetare", lucru)


@avacont_bp.route(_BAZA + "/<int:iddisp>", methods=["GET"])
@require_session
def get_dispozitie(iddisp):
    def lucru(cursor):
        cursor.execute("SELECT IdDisp, IdSubunitate, Numar, Data, Cap, CCB FROM TZ_Disp_Capitol WHERE IdDisp = %s", (iddisp,))
        antet = cursor.fetchone()
        if antet is None:
            raise DispEroare("Dispoziția nu mai există.", 404)
        nume = reguli.nume_titluri(cursor)
        cursor.execute("SELECT t.IDDispTitlu, t.Titlu, t.Suma, t.Explicatie, t.IDFXE, e.NrDoc, e.DataDoc, e.suma_debit, e.suma_credit "
                       "  FROM TZ_Disp_Titlu t LEFT JOIN FX_Extrase e ON e.IDFXE = t.IDFXE WHERE t.IDDisp = %s ORDER BY t.Titlu, t.IDDispTitlu", (iddisp,))
        titluri = {}
        for r in cursor.fetchall():
            extras = None
            if r["IDFXE"] is not None:
                extras = {"idfxe": int(r["IDFXE"]), "nrdoc": r["NrDoc"], "data": reguli.iso(r["DataDoc"]),
                          "suma": float(r["suma_debit"] or 0) or float(r["suma_credit"] or 0)}
            titluri[int(r["IDDispTitlu"])] = {"idtitlu": int(r["IDDispTitlu"]), "titlu": r["Titlu"], "denumire": nume.get(r["Titlu"], ""),
                                              "suma": float(r["Suma"]), "explicatie": r["Explicatie"] or "", "extras": extras, "linii": []}
        cursor.execute("SELECT a.IDDispSub, a.IdDispTitlu, a.IdClsf, a.Clsf, a.Valoare, a.Explicatie, c.Clsf AS ClsfNou, c.Denumire "
                       "  FROM TZ_Disp_Articol a JOIN TZ_Disp_Titlu t ON t.IDDispTitlu = a.IdDispTitlu "
                       "  JOIN Clasificatii c ON c.IDClsf = a.IdClsf WHERE t.IDDisp = %s ORDER BY c.Clsf, a.IDDispSub", (iddisp,))
        for r in cursor.fetchall():
            titluri[int(r["IdDispTitlu"])]["linii"].append(
                {"idlinie": int(r["IDDispSub"]), "idclsf": int(r["IdClsf"]), "clsf": r["Clsf"] or r["ClsfNou"], "denumire": r["Denumire"] or "",
                 "valoare": float(r["Valoare"]), "explicatie": r["Explicatie"] or ""})
        return {"dispozitie": {"iddisp": int(antet["IdDisp"]), "idsubunitate": int(antet["IdSubunitate"]), "numar": antet["Numar"],
                               "data": reguli.iso(antet["Data"]), "cap": antet["Cap"], "ccb": antet["CCB"], "titluri": list(titluri.values())}}
    return _raspunde("citirea dispoziției", lucru)


@avacont_bp.route(_BAZA + "/salveaza", methods=["POST"])
@require_session
def post_dispozitie():
    utilizator = g.session.username

    def lucru(cursor):
        cerere = salvare.citeste_cerere(request.get_json(silent=True))
        iddisp = salvare.salveaza(cursor, cerere, utilizator)
        return {"iddisp": iddisp, "legare": extrase.analizeaza(cursor, True, iddisp)}
    return _raspunde("salvarea dispoziției", lucru, scrie=True)


@avacont_bp.route(_BAZA + "/<int:iddisp>", methods=["DELETE"])
@require_session
def delete_dispozitie(iddisp):
    def lucru(cursor):
        salvare.sterge(cursor, iddisp)
        return {"sters": iddisp}
    return _raspunde("ștergerea dispoziției", lucru, scrie=True)


_INACTIV = {"activ": False, "legate": [], "de_confirmat": [], "nepotrivite": [], "fara_dispozitie": []}


@avacont_bp.route(_BAZA + "/extrase", methods=["GET"])
@require_session
def get_dispozitii_extrase():
    def lucru(cursor):
        return dict(extrase.analizeaza(cursor, False), activ=True)
    return _raspunde("citirea liniilor de extras", lucru, fara_tabele=_INACTIV)


@avacont_bp.route(_BAZA + "/extrase/verifica", methods=["POST"])
@require_session
def post_dispozitii_extrase_verifica():
    def lucru(cursor):
        return dict(extrase.analizeaza(cursor, True), activ=True)
    return _raspunde("legarea dispozițiilor de extrase", lucru, scrie=True, fara_tabele=_INACTIV)


@avacont_bp.route(_BAZA + "/extrase/leaga", methods=["POST"])
@require_session
def post_dispozitii_extrase_leaga():
    def lucru(cursor):
        corp = request.get_json(silent=True) or {}
        extrase.leaga(cursor, reguli.intreg(corp.get("idtitlu"), "idtitlu"), reguli.intreg(corp.get("idfxe"), "idfxe"))
        return {"legat": True}
    return _raspunde("legarea liniei de extras", lucru, scrie=True)


@avacont_bp.route(_BAZA + "/extrase/dezleaga", methods=["POST"])
@require_session
def post_dispozitii_extrase_dezleaga():
    def lucru(cursor):
        corp = request.get_json(silent=True) or {}
        extrase.dezleaga(cursor, reguli.intreg(corp.get("idtitlu"), "idtitlu"))
        return {"dezlegat": True}
    return _raspunde("dezlegarea liniei de extras", lucru, scrie=True)
