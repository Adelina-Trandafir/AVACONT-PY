# routes/avacont/introducere_date/burse/burse_salvare.py
"""
«Burse»: the SAVE of the operations of a bank and month, and taking beneficiaries out of them (slices AV20-09 and AV20-10; plan docs/PLANS/PLAN_AV_BURSE.md §1.2, §1.3,
§7). The routes only read the request and answer; everything that writes is in operatii/NoteC_burse.py and NoteC_burse_elimina.py, inside NoteC.salvare.

    POST /api/avacont/burse/salveaza
         { idsubunitate, an, idluna, idbanca, ids: [idbursa], op_pe_beneficiar, operatii_pe_beneficiar, idclsf, idsablone, idsablonp, idpartener | null, idcont | null,
           idlegind | null,
           evidente: [{idbursa | null, numarnc, idnota | null, nota_noua | null, data, numar}],
           plati:    [{idbursa | null, numarnc, idnota | null, nota_noua | null, data, explicatie, codang, codind}],
           confirmari: [code] }
         -> { numarnc, note: [n], an, mod: A | B | C, evidente, plati: [{idop, nrop, idoper}], valoare, parteneri_noi }
            or 409 { error, reason: CONFIRMARE, confirmare: LUNA_NOUA | PARTENERI_NOI }: nothing was written, the client asks and sends again with the code in `confirmari`.
    POST /api/avacont/burse/elimina
         { idsubunitate, idluna, idbanca, ids: [idbursa] }
         -> { eliminate, plati_sterse, evidente_sterse }
    POST /api/avacont/burse/banca-partener                                                          (slice AV20-13)
         { idsubunitate, an, idbanca, idpartener | null }   the partner associated with a bank (null = no partner)
         -> { idbanca, idpartener, partener }
"""
import logging

from flask import g, request

from routes.auth.guard import require_session

from ... import avacont_bp
from ...common import json_utf8
from ..operatii import NoteC
from ..operatii.op9 import OpEroare, _data, _intreg

logger = logging.getLogger(__name__)

MAX_BURSE = 2000


def _lista(corp, cheie, obligatoriu=True):
    valoare = corp.get(cheie)
    if valoare is None and not obligatoriu:
        return []
    if not isinstance(valoare, list):
        raise OpEroare("Câmpul «%s» nu este valid." % cheie)
    return valoare


def _bool(corp, cheie):
    valoare = corp.get(cheie)
    if valoare is None:
        return False
    if not isinstance(valoare, bool):
        raise OpEroare("Câmpul «%s» nu este valid." % cheie)
    return valoare


def _ids(corp):
    ids = [_intreg(i, "ids") for i in _lista(corp, "ids")]
    if not ids or len(ids) > MAX_BURSE:
        raise OpEroare("Alegeți între 1 și %d de burse." % MAX_BURSE)
    if len(set(ids)) != len(ids):
        raise OpEroare("Aceeași bursă apare de două ori.")
    return ids


def _nota(rand, eticheta):
    nota_noua = rand.get("nota_noua")
    if nota_noua is not None and not isinstance(nota_noua, bool):
        raise OpEroare("Alegerea notei contabile a %s nu este validă." % eticheta)
    return {"numar_nc": _intreg(rand.get("numarnc"), "numarnc", obligatoriu=False) or 0, "idnota": _intreg(rand.get("idnota"), "idnota", obligatoriu=False),
            "nota_noua": nota_noua}


def _randuri(corp, cheie, eticheta):
    out = []
    for r in _lista(corp, cheie):
        if not isinstance(r, dict):
            raise OpEroare("Un rând al %s nu este valid." % eticheta)
        rand = dict(_nota(r, eticheta), idbursa=_intreg(r.get("idbursa"), "idbursa", obligatoriu=False), data=_data(r.get("data"), "data " + eticheta))
        if cheie == "evidente":
            rand["numar"] = str(r.get("numar") or "").strip()
        else:
            rand.update(explicatie=str(r.get("explicatie") or ""), cod_ang=str(r.get("codang") or ""), cod_ind=str(r.get("codind") or ""))
        out.append(rand)
    return out


def _citeste_salvare(corp):
    if not isinstance(corp, dict):
        raise OpEroare("Corp JSON lipsă sau nevalid.")
    return {"sid": _intreg(corp.get("idsubunitate"), "idsubunitate"), "an": _intreg(corp.get("an"), "an"), "id_luna": _intreg(corp.get("idluna"), "idluna"),
            "id_banca": _intreg(corp.get("idbanca"), "idbanca"), "ids": _ids(corp), "op_pe": _bool(corp, "op_pe_beneficiar"), "oper_pe": _bool(corp, "operatii_pe_beneficiar"),
            "id_clsf": _intreg(corp.get("idclsf"), "idclsf"), "id_e": _intreg(corp.get("idsablone"), "idsablone", obligatoriu=False),
            "id_p": _intreg(corp.get("idsablonp"), "idsablonp", obligatoriu=False), "id_partener": _intreg(corp.get("idpartener"), "idpartener", obligatoriu=False),
            "id_cont": _intreg(corp.get("idcont"), "idcont", obligatoriu=False), "id_leg_ind": _intreg(corp.get("idlegind"), "idlegind", obligatoriu=False),
            "evidente": _randuri(corp, "evidente", "documentului de evidențiere"), "plati": _randuri(corp, "plati", "documentului de plată"),
            "confirmari": [str(x) for x in _lista(corp, "confirmari", obligatoriu=False)]}


@avacont_bp.route("/api/avacont/burse/salveaza", methods=["POST"])
@require_session
def post_burse_salveaza():
    """Books the evidence, the payment and the orders of the ticked scholarships, in ONE transaction."""
    db_name = g.session.db_name
    user = g.session.username
    try:
        c = _citeste_salvare(request.get_json(silent=True))
        with NoteC.salvare(db_name) as conn:
            rezultat = NoteC.salveaza_burse(conn.cursor(dictionary=True), db_name, user, c)
        return json_utf8(rezultat, 200)
    except NoteC.NoteCEroare as err:
        return json_utf8(err.corp(), err.status)   # reason CONFIRMARE + the code = a warning the page asks Da / Nu
    except (OpEroare, NoteC.PlatiEroare) as err:
        return json_utf8({"error": str(err)}, err.status)
    except Exception as err:
        logger.error("[avacont.burse] salvare %s: %s", db_name, err, exc_info=True)
        return json_utf8({"error": "Eroare la salvarea burselor: %s" % err}, 500)


@avacont_bp.route("/api/avacont/burse/elimina", methods=["POST"])
@require_session
def post_burse_elimina():
    """Takes the ticked beneficiaries out of their operations, in ONE transaction (the rows stay in the month, not operated)."""
    db_name = g.session.db_name
    user = g.session.username
    try:
        corp = request.get_json(silent=True)
        if not isinstance(corp, dict):
            raise OpEroare("Corp JSON lipsă sau nevalid.")
        c = {"sid": _intreg(corp.get("idsubunitate"), "idsubunitate"), "id_luna": _intreg(corp.get("idluna"), "idluna"), "id_banca": _intreg(corp.get("idbanca"), "idbanca"),
             "ids": _ids(corp)}
        with NoteC.salvare(db_name) as conn:
            rezultat = NoteC.elimina_burse(conn.cursor(dictionary=True), user, c)
        return json_utf8(rezultat, 200)
    except NoteC.NoteCEroare as err:
        return json_utf8(err.corp(), err.status)
    except (OpEroare, NoteC.PlatiEroare) as err:
        return json_utf8({"error": str(err)}, err.status)
    except Exception as err:
        logger.error("[avacont.burse] eliminare %s: %s", db_name, err, exc_info=True)
        return json_utf8({"error": "Eroare la scoaterea burselor din operații: %s" % err}, 500)


@avacont_bp.route("/api/avacont/burse/banca-partener", methods=["POST"])
@require_session
def post_burse_banca_partener():
    """Associates a bank of the scholarships with a partner of the unit (or removes the association), in ONE transaction (slice AV20-13)."""
    db_name = g.session.db_name
    try:
        corp = request.get_json(silent=True)
        if not isinstance(corp, dict):
            raise OpEroare("Corp JSON lipsă sau nevalid.")
        sid, an = _intreg(corp.get("idsubunitate"), "idsubunitate"), _intreg(corp.get("an"), "an")
        id_banca, id_partener = _intreg(corp.get("idbanca"), "idbanca"), _intreg(corp.get("idpartener"), "idpartener", obligatoriu=False)
        with NoteC.salvare(db_name) as conn:
            cursor = conn.cursor(dictionary=True)
            sub = NoteC.subunitate_pentru(cursor, None, sid)
            cursor.execute("SELECT IdBanca FROM TZ_BurseBanci WHERE IdBanca = %s AND IdSubunitate = %s FOR UPDATE", (id_banca, sid))
            if cursor.fetchone() is None:
                raise OpEroare("Banca aleasă nu există în subunitate. Reîncărcați lista.", 404)
            partener = None
            if id_partener is not None:
                partener = NoteC.partener_al_sursei(cursor, id_partener, sub["SursaSector"], an)
                if partener is None:
                    raise OpEroare("Partenerul ales nu mai există.", 404)
            cursor.execute("UPDATE TZ_BurseBanci SET IdPartener = %s WHERE IdBanca = %s", (id_partener, id_banca))
        return json_utf8({"idbanca": id_banca, "idpartener": id_partener, "partener": partener["DenumirePartener"] if partener else ""}, 200)
    except NoteC.NoteCEroare as err:
        return json_utf8(err.corp(), err.status)
    except (OpEroare, NoteC.PlatiEroare) as err:
        return json_utf8({"error": str(err)}, err.status)
    except Exception as err:
        logger.error("[avacont.burse] banca-partener %s: %s", db_name, err, exc_info=True)
        return json_utf8({"error": "Eroare la asocierea băncii cu partenerul: %s" % err}, 500)
