# routes/efactura/primite_ke_routes.py
"""
Routes of the links invoice <-> reception (slices KE01..KE07, plan docs/KE_PLAN.md). All `@require_session`; the unit and the role are the
session's. The rules are in primite_ke.py. Every WRITE needs the role «Contabil» (403 ROL_INTERZIS otherwise).

  GET    /api/efactura/primite/<id>/ke                 -> { poate_scrie, total, alocat, rest, stare, nealocat_liniilor, fara_clasificatie,
                                                           linii: [{ IdLinie, NrLinie, Denumire, Cpv, Valoare, CotaTVA, CotaDedusa,
                                                                     ValoareCuTVA, IdClsf, Clsf }],
                                                           pe_clasificatie: [{ IdClsf, Clsf, Valoare, Alocat, Rest }],
                                                           legaturi: [{ IdLegatura, CodAngajament, IdClsf, Clsf, Suma, Tip, UN, IDRR, IDRH, IDR,
                                                                        DataR, TipReceptie, DescriereR, AsteaptaDescarcarea }],
                                                           angajamente: [{ CodAngajament, Descriere, Stare, Sursa }] }
  PUT    /api/efactura/primite/<id>/ke/clasificatii    body { linii: [{ IdLinie, IdClsf | null }] } -> the state as GET
  GET    /api/efactura/ke/angajamente?q=               -> { angajamente: [{ CodAngajament, Descriere, Alias, Stare, DataCreare, Parteneri }] }
  GET    /api/efactura/ke/angajament/<cod>/receptii?data=aaaa-ll-zz   (KE20-02: data = the day of an invoice -> the receptions as they stood THEN, links of invoices up to it)
                                                       -> { indicatori: [...], receptii: [{ IDRR, DataR, TipReceptie, Descriere, IDRH, Total,
                                                           pe_clasificatie: [{ IdClsf, Clsf, Valoare, Alocat, Rest }] }], la_data }
  POST   /api/efactura/primite/<id>/ke/verifica        body { CodAngajament, Tip, IDRR?, alocari: [{ IdClsf, Suma }], surplus?: [{ IdClsf, Suma > 0 }] }   (surplus = KE20-01: the value the
                                                       new / modified reception takes ABOVE the invoices; never a link; sent once per reception)
                                                       -> { ok, probleme, avertismente, randuri: [{ IdClsf, CodAI, CodIndicator, Clsf, ClsfSal, SS,
                                                                                                  Suma, Surplus, ValoareVeche?, ValoareNoua? }] }
  GET    /api/efactura/ke/angajament/<cod>/disponibil?data=aaaa-ll-zz   (KE12-03) -> { ziua, indicatori: [{ IdClsf, CodIndicator, Buget|null, Receptii }], avertismente }
  POST   /api/efactura/primite/<id>/ke/legaturi        body { CodAngajament, Tip, IDRR?, IDRH?, IDR?, alocari, la_data? } -> 201, the state as GET   (la_data = KE20-02, Tip existenta: the day the rest was measured on)
  DELETE /api/efactura/primite/<id>/ke/legaturi/<idl>  -> the state as GET
  POST   /api/efactura/ke/propuneri                    (KE16) body { facturi: [IdPrimita], angajamente?: [CodAngajament] } -> { zile_dupa_factura, omise,
                                                           angajamente: [{ CodAngajament, Descriere }],
                                                           receptii: [{ IDRR, CodAngajament, DataR, TipReceptie, Descriere, IdClsf, Clsf, Rest }]   (per reception AND classification, with rest),
                                                           facturi: [{ IdPrimita, NrFact, DataFact, Furnizor, Total, IdClsfLinii, angajamente: [Cod], angajament,
                                                           propunere: { IDRR, IdClsf, CodAngajament } | null, motiv }] }   (reads only)
  POST   /api/efactura/ke/propuneri/aplica             (KE16) body { legaturi: [{ IdPrimita, CodAngajament, IDRR, IdClsf, Suma }], angajamente?: [Cod] } -> 201 { legate }  (all or none)

Errors are `{ "error": "<text>", "reason": "<CODE>" }`. Audit journal: EF_KE_CLASIFICARE, EF_KE_LEGA, EF_KE_STERGE.
"""
from flask import g, request

from . import efactura_bp, primite_ke, primite_ke_propuneri
from .factura_routes import _audit, _body, _guarded, _json, _query_text
from .tokens import EfEroare
from routes.auth.guard import require_session


def _role():
    return (getattr(g.session, "ctx", None) or {}).get("Role")


def _text(body, key):
    value = body.get(key)
    if not isinstance(value, str) or not value.strip():
        raise EfEroare(f"«{key}» trebuie sa fie text.", "CAMP_INVALID", 400)
    return value.strip()


def _optional_int(body, key):
    value = body.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise EfEroare(f"«{key}» trebuie sa fie un numar intreg.", "CAMP_INVALID", 400)
    return value


@efactura_bp.route("/api/efactura/primite/<int:id_primita>/ke", methods=["GET"])
@require_session
@_guarded("ke/starea")
def ke_starea(id_primita):
    return _json(primite_ke.starea(g.session.db_name, id_primita, _role()))


@efactura_bp.route("/api/efactura/primite/<int:id_primita>/ke/clasificatii", methods=["PUT"])
@require_session
@_guarded("ke/clasificatii")
def ke_clasificatii(id_primita):
    body = _body()
    if set(body) - {"linii"}:
        raise EfEroare("Corpul poate contine doar «linii».", "CAMP_NEPERMIS", 400)
    primite_ke.seteaza_clasificatii(g.session.db_name, id_primita, _role(), body.get("linii"))
    _audit("EF_KE_CLASIFICARE", str(id_primita), "linii=%d" % len(body.get("linii") or []))
    return _json(primite_ke.starea(g.session.db_name, id_primita, _role()))


@efactura_bp.route("/api/efactura/ke/angajamente", methods=["GET"])
@require_session
@_guarded("ke/angajamente")
def ke_angajamente():
    return _json(primite_ke.angajamente(g.session.db_name, _query_text()))


@efactura_bp.route("/api/efactura/ke/angajament/<path:cod>/receptii", methods=["GET"])
@require_session
@_guarded("ke/receptii")
def ke_receptii(cod):
    return _json(primite_ke.receptii_angajament(g.session.db_name, cod, request.args.get("data")))


@efactura_bp.route("/api/efactura/ke/angajament/<path:cod>/disponibil", methods=["GET"])
@require_session
@_guarded("ke/disponibil")
def ke_disponibil(cod):
    return _json(primite_ke.disponibil(g.session.db_name, cod, request.args.get("data"),
                                      detalii=request.args.get("detalii") == "1"))


@efactura_bp.route("/api/efactura/primite/<int:id_primita>/ke/verifica", methods=["POST"])
@require_session
@_guarded("ke/verifica")
def ke_verifica(id_primita):
    body = _body()
    if set(body) - {"CodAngajament", "Tip", "IDRR", "alocari", "surplus"}:
        raise EfEroare("Corpul contine campuri nepermise.", "CAMP_NEPERMIS", 400)
    return _json(primite_ke.verifica(g.session.db_name, id_primita, _role(), _text(body, "CodAngajament"), _text(body, "Tip"),
                                     body.get("alocari"), _optional_int(body, "IDRR"), body.get("surplus")))


@efactura_bp.route("/api/efactura/primite/<int:id_primita>/ke/legaturi", methods=["POST"])
@require_session
@_guarded("ke/leaga")
def ke_leaga(id_primita):
    body = _body()
    if set(body) - {"CodAngajament", "Tip", "IDRR", "IDRH", "IDR", "alocari", "la_data"}:
        raise EfEroare("Corpul contine campuri nepermise.", "CAMP_NEPERMIS", 400)
    state = primite_ke.leaga(g.session.db_name, id_primita, _role(), g.session.username, _text(body, "CodAngajament"),
                             _text(body, "Tip"), _optional_int(body, "IDRR"), _optional_int(body, "IDRH"), _optional_int(body, "IDR"),
                             body.get("alocari"), body.get("la_data"))
    _audit("EF_KE_LEGA", str(id_primita), "cod=%s tip=%s" % (body.get("CodAngajament"), body.get("Tip")))
    return _json(state, 201)


@efactura_bp.route("/api/efactura/ke/propuneri", methods=["POST"])
@require_session
@_guarded("ke/propuneri")
def ke_propuneri():
    body = _body()
    if set(body) - {"facturi", "angajamente"}:
        raise EfEroare("Corpul poate contine doar «facturi» si «angajamente».", "CAMP_NEPERMIS", 400)
    return _json(primite_ke_propuneri.propuneri(g.session.db_name, _role(), body.get("facturi"), body.get("angajamente")))


@efactura_bp.route("/api/efactura/ke/propuneri/aplica", methods=["POST"])
@require_session
@_guarded("ke/propuneri-aplica")
def ke_propuneri_aplica():
    body = _body()
    if set(body) - {"legaturi", "angajamente"}:
        raise EfEroare("Corpul poate contine doar «legaturi» si «angajamente».", "CAMP_NEPERMIS", 400)
    answer = primite_ke_propuneri.aplica(g.session.db_name, _role(), g.session.username, body.get("legaturi"), body.get("angajamente"))
    _audit("EF_KE_LEGA_MASA", "-", "legaturi=%d" % answer["legate"])
    return _json(answer, 201)


@efactura_bp.route("/api/efactura/primite/<int:id_primita>/ke/legaturi/<int:id_legatura>", methods=["DELETE"])
@require_session
@_guarded("ke/sterge")
def ke_sterge(id_primita, id_legatura):
    state = primite_ke.sterge_legatura(g.session.db_name, id_primita, _role(), id_legatura)
    _audit("EF_KE_STERGE", str(id_primita), "legatura=%d" % id_legatura)
    return _json(state)
