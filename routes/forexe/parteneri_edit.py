# routes/forexe/parteneri_edit.py
"""
The «Parteneri» window of K-BOT (slice 0087-02): the partners of the session's database, their
details and their «coduri angajament» (since slice 0121-03: the links of the supplier's CodFiscal in
Parteneri_Angajamente / Parteneri_Angajamente_Indicatori, see partner_links.py).

    GET    /api/forexe/nomenclatoare/parteneri[?grupuri=toate[&filtre=macheta]]
        -> 200 { "partners": [ { "id_partener", "id_unitate", "ss", "cod_partener", "denumire",
                                 "cod_fiscal", "cont_iban", "banca", "adresa", "tip", "ascuns",
                                 "grup": "furnizor" | "intern" | "burse",
                                 "conturi": [ { "id_cont", "iban", "banca", "implicit" } ],
                                 "activ", "anaf_sincronizat": "yyyy-mm-dd hh:mm:ss" | null (slice 0093-02), "coduri": [ { "id", "id_leg", "id_clsf", "clsf", "denumire_clsf",
                                                        "cont_bancar", "id_cont", "cod_ang", "cod_ind" } ] } ],
                 "clasificatii": [ { "id_clsf", "clsf", "denumire", "ss", "id_unitate" } ],
                 "units": [ { "id_unitate", "ss" } ],
                 "bic": { "BTRL": "Banca Transilvania", ... },
                 "cf_unitate": "21015411" }

    GET    /api/forexe/nomenclatoare/parteneri/anaf/<cod_fiscal>
        -> 200 { "cui", "denumire", "adresa" } | 400 bad code | 404 unknown to ANAF | 502 ANAF down

    POST   /api/forexe/nomenclatoare/parteneri
        { "partner": { "id_partener": null|n, "ss": "02A", "cod_partener", "denumire", "cod_fiscal",
                       "adresa", "ascuns" },
          "conturi": [ { "id_cont": null|n, "iban", "banca", "implicit" } ], "conturi_sterse": [IdCont],
          "coduri": [ { "id": null|n, "id_leg": null|n, "cont_bancar", "id_cont", "cod_ang", "cod_ind" } ],
          "coduri_sterse": [ids of removed indicators], "legaturi_sterse": [ids of removed links without indicator] }
        -> 200 { "id_partener": n }

    DELETE /api/forexe/nomenclatoare/parteneri/<id_partener>
        -> 200 { "deleted": 1 } | 409 when the partner is used on documents

MAPPING (MariaDB_Schema/AVACONT_SURSA.sql)
  * Parteneri: IdUnitate NOT NULL, unique (IdUnitate, CodPartener). A new partner goes into the
    unit of the sector-source the window was opened on (the session's SS, sent as "ss").
  * «Coduri angajament» (slice 0121-03): the rows belong to the SUPPLIER's normalized CodFiscal, not to this unit's partner
    row -- one row per indicator (CodAng + CodInd = CodAI, IdCont), or a link with no indicator (cod_ind empty, "id"
    null, "id_leg" set). The classification is only shown: it comes from FX_Indicatori.IdClsf by CodAI (0 when the
    indicator is unknown to FX_Indicatori or the link has none). Parteneri_Coduri is no longer read or written. A partner whose CodFiscal
    normalizes to nothing has no codes (the window disables the grid; a save with codes is refused). Deleting a partner
    leaves the links: they belong to the CodFiscal, other units' partner rows may share it.
  * Slice 0093 (operator, 29.09.2026) -- without `grupuri` the list has ONLY partners with Tip = '1', a
    non-empty CodFiscal that is not the unit's own; hidden ones (Ascuns = 1) are sent too, flagged "ascuns", so the
    partners without activity that the query 0122_08 hid still show when the window's «fara activitate» choice is ticked;
    partners sharing a fiscal code are shown once, the first one found (visible first, then lowest IdPartener). Codes
    compare as digits only (normalize_cf: "RO 123" = "123").
  * Slice AV19-01, `grupuri=toate` (the window since AV19-01): also the internal partners ("intern": Tip 2, or any Tip
    with the unit's own code; never grouped by fiscal code, no angajament codes, "activ" by IdPartener only) and the
    scholarship beneficiaries ("burse": Tip 3; one partner per CNP). The unit's own code is
    AVACONT_COMUN.Unitati_Date.CodFiscal, else Unitati.CF.
  * SLICE-AV20-12, `grupuri=toate&filtre=macheta`: every local row and its supplier, person and commitment membership
    for the exclusive filters. The ANAF and beneficiary choices keep the legacy supplier representatives.
  * A save keeps the partner's Tip; a new partner is Tip 1.
  * Accounts (slice AV19-01, utils/partner_accounts.py): a partner has a list of accounts; "cont_iban" / "banca" of the
    answer are the proposed one (marked «implicit», else the only one, else empty). A K-BOT version from before the list
    sends only "cont_iban" / "banca" (no "conturi"): see `partner_accounts.set_single_account`.
  * One partner per fiscal code: a save that brings a code another partner (not Tip 2) already has is
    refused. Checked here, NOT as a MariaDB constraint -- the Access data carries duplicates.
    An existing partner whose code did not change is not re-checked, so the legacy
    duplicates stay editable. A Tip 2 partner is not checked and may have no code.
  * "activ" (a partner WITH activity): since slice 0122-03 by its CodFiscal -- it is the CodPartener of a DDF
    section A / B row or of an ORD table row (they hold the normalized CodFiscal), or its CodFiscal is on a DDF
    header. The old test by IdPartener stays as well, for the databases the one-time query 0122_01 has not reached.

SLICE AV20-01 -- THE PERSON. A partner of any Tip whose fiscal code is a valid CNP points at its person (Parteneri.IdOm, Persoane,
  utils/persoane.py); the save writes the person's name and address and hands the row's own accounts to the person, shared by every
  code of that CNP. The answer is unchanged.

SLICE AV19-05 -- THE SUPPLIER. A partner of Tip 1 with a valid fiscal code has a supplier (Parteneri.IdFurnizor, AVACONT_COMUN.Furnizori, utils/furnizori.py);
  the accounts, the angajament codes and the beneficiaries (utils/partner_beneficiari.py) belong to the supplier, shared by every unit.
  A new code is looked up in Furnizori, else asked at ANAF and written; a code ANAF does not return as a firm keeps the partner row only
  (the answer says why: "furnizor_status"). The list sends, per partner: "id_furnizor", "furnizor" { id_furnizor, cod_fiscal, denumire,
  adresa, sincronizat }, "anaf_sincronizat" (the supplier's), "beneficiari" [ { id_furnizor, cod_fiscal, denumire } ]. A save may carry
  "beneficiari": [IdFurnizor] (the whole list of the emitter). A partner without a supplier has no angajament codes and no beneficiaries.

WHY DELETE REFUSES A PARTNER WITH ACTIVITY. FX_DDF_REV_SA, FX_DDF_REV_SB and FX_ORD_TBL point at
Parteneri with ON DELETE CASCADE (until slice 0122-04 drops those keys): deleting a partner that rows still
name by IdPartener would silently delete document rows, so that is always refused. A partner used only through
its CodFiscal (slice 0122) may be deleted while ANOTHER Parteneri row has the same CodFiscal (the supplier
stays); the LAST row of a CodFiscal with activity can only be hidden («Ascuns»).
"""
import json
import logging

import mysql.connector
from flask import g, current_app, request

from routes.auth.guard import require_session
from routes.inregistrare import anaf
from utils import furnizori, partner_beneficiari, persoane
from utils import partner_accounts as accounts
from utils.current_source import UNITS_SQL
from utils.database import get_kbot_connection, get_kbot_comun_connection
from utils.unitati_proiect import not_project

from . import forexe_bp, partner_links

logger = logging.getLogger(__name__)

# Slice 0122-03. Two kinds of activity: by the row id (legacy rows of Access, removed by the one-time query 0122_01) and by the
# CodFiscal (the supplier is the normalized CodFiscal in CodPartener of the document rows).
_ACTIVE_BY_ID = (
    "(EXISTS (SELECT 1 FROM FX_DDF_REV_SA A WHERE A.IdPartener = P.IdPartener) "
    " OR EXISTS (SELECT 1 FROM FX_DDF_REV_SB B WHERE B.IdPartener = P.IdPartener) "
    " OR EXISTS (SELECT 1 FROM FX_ORD_TBL T WHERE T.IdPartener = P.IdPartener))"
)
_ACTIVE_BY_CF = (
    "(COALESCE(P.CodFiscal, '') <> '' "
    " AND (" + partner_links.fiscal_sql("P.CodFiscal") + " IN ("
    "        SELECT CodPartener FROM FX_DDF_REV_SA WHERE CodPartener IS NOT NULL "
    "        UNION SELECT CodPartener FROM FX_DDF_REV_SB WHERE CodPartener IS NOT NULL "
    "        UNION SELECT CodPartener FROM FX_ORD_TBL WHERE CodPartener IS NOT NULL) "
    "      OR EXISTS (SELECT 1 FROM FX_DDF D WHERE D.CodFiscal = P.CodFiscal)))"
)
_ACTIVE = "(" + _ACTIVE_BY_ID + " OR " + _ACTIVE_BY_CF + ")"
# The fiscal-code filters that need normalizing (unit CF, grouping) are applied in Python.
# Hidden rows (Ascuns = 1) are sent too. Visible-first ordering lets the legacy catalog and the ANAF
# selection prefer the visible row when a fiscal code occurs more than once.
_SQL_PARTNERS_HEAD = (
    "SELECT P.IdPartener, P.IdUnitate, U.SursaSector, P.CodPartener, P.DenumirePartener, "
    "       P.CodFiscal, P.Adresa, P.Tip, P.Ascuns, P.IdFurnizor, "
    f"      {_ACTIVE_BY_ID} AS ActivId, "
    f"      {_ACTIVE} AS Activ "
    "  FROM Parteneri P LEFT JOIN " + UNITS_SQL + " U ON U.IdUnitate = P.IdUnitate "
)
_SQL_PARTNERS_ORDER = " ORDER BY (COALESCE(P.Ascuns, 0) <> 0), P.IdPartener"
_SQL_SUPPLIERS = (
    _SQL_PARTNERS_HEAD +
    " WHERE TRIM(COALESCE(P.Tip, '')) = '1' "
    "   AND TRIM(COALESCE(P.CodFiscal, '')) <> '' " + _SQL_PARTNERS_ORDER
)
_SQL_EVERY_PARTNER = _SQL_PARTNERS_HEAD + _SQL_PARTNERS_ORDER
_SQL_FISCAL_CODES = (
    "SELECT IdPartener, CodPartener, DenumirePartener, CodFiscal, Ascuns FROM Parteneri "
    " WHERE TRIM(COALESCE(CodFiscal, '')) <> '' AND TRIM(COALESCE(Tip, '')) <> '2' ORDER BY IdPartener"
)
_SQL_CLSF = (
    "SELECT IDClsf, Clsf, Denumire, SS, IdUnitate FROM Clasificatii WHERE " + not_project("Clasificatii.IdUnitate") +
    " ORDER BY Clsf, SS"
)
_SQL_UNITS = "SELECT IdUnitate, SursaSector FROM " + UNITS_SQL + " U ORDER BY IdUnitate"
_ER_NO_TABLE = 1146

_SQL_ONE = "SELECT IdPartener, IdUnitate, CodPartener, CodFiscal, Tip, IdFurnizor FROM Parteneri WHERE IdPartener = %s"
# ById / ByCf: the two kinds of activity; Altele: how many OTHER Parteneri rows have the same normalized CodFiscal.
_SQL_ONE_ACTIVE = (
    f"SELECT P.Tip, P.CodFiscal, {_ACTIVE_BY_ID} AS ById, {_ACTIVE_BY_CF} AS ByCf, "
    "       (SELECT COUNT(*) FROM Parteneri Q WHERE Q.IdPartener <> P.IdPartener AND COALESCE(Q.CodFiscal, '') <> '' "
    f"          AND {partner_links.fiscal_sql('Q.CodFiscal')} = {partner_links.fiscal_sql('P.CodFiscal')}) AS Altele "
    "  FROM Parteneri P WHERE P.IdPartener = %s"
)
_SQL_INSERT = (
    "INSERT INTO Parteneri (IdUnitate, CodPartener, DenumirePartener, CodFiscal, "
    "Adresa, Tip, Ascuns, IdFurnizor, Provenienta) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'manual')"
)
_SQL_UPDATE = (
    "UPDATE Parteneri SET CodPartener = %s, DenumirePartener = %s, CodFiscal = %s, "
    "Adresa = %s, Ascuns = %s, IdFurnizor = %s WHERE IdPartener = %s"
)
_SQL_DELETE = "DELETE FROM Parteneri WHERE IdPartener = %s"
_SQL_UNIT_OF_SS = "SELECT IdUnitate FROM " + UNITS_SQL + " U WHERE SursaSector = %s ORDER BY IdUnitate"

# Parteneri.CodPartener is varchar(50); the other text columns are varchar(255).
_MAX = {"cod_partener": 50}

# The type of a partner added in the window; a saved partner keeps its own.
_TIP_NEW = "1"


# A request the operator can fix; the message is Romanian and goes to the `error` field.
# The link rules (partner_links) refuse with the same class.
_Refused = partner_links.LinkRefused


def _json_utf8(payload, status):
    """A JSON response with LITERAL diacritics (ensure_ascii=False)."""
    body = json.dumps(payload, ensure_ascii=False, default=str)
    return current_app.response_class(body, status=status, mimetype="application/json")


def _text(value) -> str:
    return "" if value is None else str(value).strip()


def _field(row: dict, key: str, label: str):
    """Trimmed text, or None when empty; refused past the column width."""
    value = _text(row.get(key))
    limit = _MAX.get(key, 255)
    if len(value) > limit:
        raise _Refused(f"«{label}» are peste {limit} caractere.")
    return value or None


def _rollback(conn):
    if conn is None:
        return
    try:
        conn.rollback()
    except Exception:
        logger.warning("[forexe.parteneri_edit] rollback failed", exc_info=True)


def _comun_lookups(db_name: str):
    """(the unit's own code, normalized; {BIC code: bank name}) from AVACONT_COMUN."""
    conn = None
    try:
        conn = get_kbot_comun_connection()
        cursor = conn.cursor(dictionary=True, buffered=True)
        unit_cf = accounts.unit_cui(cursor, db_name)
        return unit_cf, accounts.read_bic(cursor)
    finally:
        if conn is not None:
            conn.close()


def _beneficiaries(cursor) -> dict:
    """{emitter IdFurnizor: [beneficiary]}. {} while the table does not exist yet (sql/AV19_05_02_beneficiari.sql)."""
    try:
        return partner_beneficiari.all_of_database(cursor)
    except mysql.connector.Error as e:
        if getattr(e, "errno", None) == _ER_NO_TABLE:
            logger.warning("[forexe.parteneri_edit] Parteneri_Beneficiari does not exist: no beneficiaries")
            return {}
        raise


def _listed(rows, unit_cf: str, every_group: bool) -> list:
    """[(group, row)] of the partners the window lists: one supplier per fiscal code, one scholarship beneficiary per CNP,
    every internal partner (the last two only with `every_group`)."""
    result = []
    seen = {"furnizor": set(), "burse": set()}
    for r in rows:
        tip = _text(r["Tip"])
        if accounts.is_internal(tip, r["CodFiscal"], unit_cf):
            if every_group:
                result.append(("intern", r))
            continue
        if tip == "1":
            group = "furnizor"
        elif tip == "3" and every_group:
            group = "burse"
        else:
            continue
        cf = anaf.normalize_cf(r["CodFiscal"])
        if not cf:
            if group == "burse":
                result.append((group, r))
            continue
        if cf in seen[group]:
            continue
        seen[group].add(cf)
        result.append((group, r))
    return result


def _macheta_partners(p_cursor, p_rows, p_unit_cf, p_book, p_codes, p_suppliers, p_beneficiaries, p_bic) -> list:
    """Every local row for the exclusive filters. Keep the existing supplier representatives for ANAF and beneficiaries."""
    representatives = {r["IdPartener"] for group, r in _listed(p_rows, p_unit_cf, True) if group == "furnizor"}
    supplier_ids_by_cf = {supplier["cod_fiscal"]: supplier_id for supplier_id, supplier in p_suppliers.items()}
    try:
        p_cursor.execute(f"SELECT CNP FROM {persoane.TABLE}")
        cnps = {r["CNP"] for r in p_cursor.fetchall()}
    except mysql.connector.Error as error:
        if error.errno != _ER_NO_TABLE:
            raise
        logger.warning("[forexe.parteneri_edit] Persoane does not exist: no natural persons")
        cnps = set()

    partners = []
    for row in p_rows:
        tip = _text(row["Tip"])
        if accounts.is_internal(tip, row["CodFiscal"], p_unit_cf):
            group = "intern"
        elif tip == "1" and anaf.normalize_cf(row["CodFiscal"]):
            group = "furnizor"
        elif tip == "3":
            group = "burse"
        else:
            group = "altul"

        partner = _partner_json(group, row, p_book, p_codes, p_suppliers, p_beneficiaries, p_bic)
        supplier_id = (partner["furnizor"] or {}).get("id_furnizor")
        if supplier_id is None:
            supplier_id = supplier_ids_by_cf.get(furnizori.cf_furnizor(row["CodFiscal"]))
        cnp = "".join(partner["cod_fiscal"].split())
        partner.update({
            "in_furnizori": supplier_id is not None,
            "in_persoane": row["Tip"] is not None and tip != "2" and cnp in cnps,
            "are_angajamente": bool(p_codes.get(supplier_id)),
            "reprezentant_furnizor": row["IdPartener"] in representatives,
        })
        partners.append(partner)
    return partners


def _partner_json(group: str, r, book, codes: dict, suppliers: dict, beneficiaries: dict, bic: dict) -> dict:
    owned = book.of_partner(r["IdPartener"])
    id_furnizor = int(r["IdFurnizor"]) if r["IdFurnizor"] is not None else None
    supplier = suppliers.get(id_furnizor) if id_furnizor else None
    for account in owned:
        account["banca"] = account["banca"] or accounts.bank_from_iban(account["iban"], bic)
    proposed = accounts.default_account(owned)
    internal = group == "intern"
    return {
        "id_partener": int(r["IdPartener"]),
        "id_unitate": int(r["IdUnitate"]),
        "ss": _text(r["SursaSector"]),
        "cod_partener": _text(r["CodPartener"]),
        "denumire": _text(r["DenumirePartener"]),
        "cod_fiscal": _text(r["CodFiscal"]),
        "cont_iban": proposed["iban"] if proposed else "",
        "banca": proposed["banca"] if proposed else "",
        "conturi": owned,
        "adresa": _text(r["Adresa"]),
        "tip": _text(r["Tip"]),
        "grup": group,
        "ascuns": bool(r["Ascuns"]),
        # The code of an internal partner is the unit's own or ignored: it links nothing.
        "activ": bool(r["ActivId"] if internal else r["Activ"]),
        "id_furnizor": id_furnizor,
        "furnizor": ({"id_furnizor": supplier["id_furnizor"], "cod_fiscal": supplier["cod_fiscal"], "denumire": supplier["denumire"],
                      "adresa": supplier["adresa"], "sincronizat": supplier["sincronizat"]} if supplier else None),
        "anaf_sincronizat": supplier["sincronizat"] if supplier else None,
        "coduri": [] if internal or not id_furnizor else codes.get(id_furnizor, []),
        "beneficiari": [] if internal or not id_furnizor else beneficiaries.get(id_furnizor, []),
    }


@forexe_bp.route("/api/forexe/nomenclatoare/parteneri", methods=["GET"])
@require_session
def get_parteneri():
    """Every partner of the session's database, with its codes and the lists the window needs."""
    db_name = g.session.db_name
    every_group = request.args.get("grupuri") == "toate"
    macheta_filters = every_group and request.args.get("filtre") == "macheta"
    conn = None
    try:
        unit_cf, bic = _comun_lookups(db_name)
        conn = get_kbot_connection(db_name)
        cursor = conn.cursor(dictionary=True, buffered=True)
        codes = partner_links.read_links(cursor)
        suppliers = furnizori.all_suppliers(cursor)
        beneficiaries = _beneficiaries(cursor)
        book = accounts.AccountBook(cursor)
        cursor.execute(_SQL_EVERY_PARTNER if every_group else _SQL_SUPPLIERS)
        rows = cursor.fetchall()
        if macheta_filters:
            partners = _macheta_partners(cursor, rows, unit_cf, book, codes, suppliers, beneficiaries, bic)
        else:
            partners = [_partner_json(group, r, book, codes, suppliers, beneficiaries, bic)
                        for group, r in _listed(rows, unit_cf, every_group)]
        cursor.execute(_SQL_CLSF)
        clasificatii = [{
            "id_clsf": int(r["IDClsf"]),
            "clsf": _text(r["Clsf"]),
            "denumire": _text(r["Denumire"]),
            "ss": _text(r["SS"]),
            "id_unitate": int(r["IdUnitate"]) if r["IdUnitate"] is not None else None,
        } for r in cursor.fetchall()]
        cursor.execute(_SQL_UNITS)
        units = [{"id_unitate": int(r["IdUnitate"]), "ss": _text(r["SursaSector"])}
                 for r in cursor.fetchall()]
        return _json_utf8({"partners": partners, "clasificatii": clasificatii, "units": units,
                           "bic": bic, "cf_unitate": unit_cf}, 200)
    except Exception as e:
        logger.error("[forexe.parteneri_edit] list %s: %s", db_name, e, exc_info=True)
        return _json_utf8({"error": f"Eroare la citirea partenerilor: {e}"}, 500)
    finally:
        if conn is not None:
            conn.close()


def _unit_for_new(cursor, ss: str) -> int:
    if not ss:
        raise _Refused("Nu se știe sursa-sectorul pentru partenerul nou.")
    cursor.execute(_SQL_UNIT_OF_SS, (ss,))
    rows = cursor.fetchall()
    if not rows:
        raise _Refused(f"Sursa-sectorul {ss} nu are o unitate în această bază de date.")
    return int(rows[0]["IdUnitate"])


def _check_fiscal_code(cursor, cf: str, id_partener, unit_cf: str):
    """Refuses the unit's own code and a code another partner already has."""
    if cf == unit_cf:
        raise _Refused("Codul fiscal este chiar al unității; unitatea nu poate fi propriul partener.")
    cursor.execute(_SQL_FISCAL_CODES)
    for r in cursor.fetchall():
        if id_partener is not None and int(r["IdPartener"]) == id_partener:
            continue
        if anaf.normalize_cf(r["CodFiscal"]) == cf:
            hidden = " (partener ascuns)" if r["Ascuns"] else ""
            raise _Refused(f"Există deja un partener cu codul fiscal {_text(r['CodFiscal'])}: "
                           f"{_text(r['CodPartener'])} — {_text(r['DenumirePartener'])}{hidden}.\n"
                           f"Poate exista un singur partener pentru un cod fiscal.")


def propagate_to_same_cf(cursor, id_partener: int, cod_fiscal, denumire, adresa) -> int:
    """
    Slice 0093-03: the other Parteneri rows of the SAME supplier (the same CodFiscal in another unit, or written another
    way: «RO 123» = «123») get what was just saved. The window shows one row per CodFiscal, but the rest of K-BOT (the DDF
    editor, the summary...) groups by CodFiscal over all the rows, so a row left with the old name made the old name come
    back. Name and address only (the accounts belong to the CodFiscal since slice AV19-01). Internal rows (Tip 2) are
    left alone. CodPartener, Tip, Ascuns and the fiscal code text stay each row's own. Returns how many rows were changed.
    The caller never passes the unit's own code.
    """
    key = partner_links.normalize_cui(cod_fiscal)
    if not key:
        return 0
    cursor.execute(
        "UPDATE Parteneri SET DenumirePartener = %s, Adresa = %s WHERE IdPartener <> %s "
        "AND COALESCE(CodFiscal, '') <> '' AND TRIM(COALESCE(Tip, '')) <> '2' "
        f"AND {partner_links.fiscal_sql('CodFiscal')} = %s",
        (denumire, adresa, id_partener, key))
    return cursor.rowcount


def _bind_same_code(cursor, id_furnizor: int, cod_fiscal, unit_cf: str, except_id: int) -> int:
    """The other partner rows of the same code (another unit) that have no supplier yet receive it, with their own accounts."""
    cf = furnizori.cf_furnizor(cod_fiscal)
    cursor.execute("SELECT IdPartener, Tip, CodFiscal FROM Parteneri WHERE IdFurnizor IS NULL AND IdPartener <> %s "
                   "AND TRIM(COALESCE(Tip, '')) = '1' AND TRIM(COALESCE(CodFiscal, '')) <> ''", (except_id,))
    bound = 0
    for r in cursor.fetchall():
        if furnizori.cf_furnizor(r["CodFiscal"]) == cf and accounts.may_have_supplier(r["Tip"], r["CodFiscal"], unit_cf):
            accounts.attach_supplier(cursor, int(r["IdPartener"]), id_furnizor)
            bound += 1
    return bound


def _save_partner_row(cursor, partner: dict, unit_cf: str):
    """Writes the Parteneri row and its supplier, or its person (slice AV20-01); the accounts of the row go to the supplier or the
    person it receives. Returns (IdPartener, owner of the accounts, IdFurnizor | None, status of the supplier)."""
    cod = _field(partner, "cod_partener", "Cod partener")
    if cod is None:
        raise _Refused("Codul partenerului este obligatoriu.")
    denumire = _field(partner, "denumire", "Denumire partener")
    if denumire is None:
        raise _Refused("Denumirea partenerului este obligatorie.")
    cod_fiscal = _field(partner, "cod_fiscal", "Cod fiscal")
    adresa = _field(partner, "adresa", "Adresa")
    ascuns = 1 if partner.get("ascuns") else 0
    cf = anaf.normalize_cf(cod_fiscal)

    id_partener = partner.get("id_partener")
    stored = None
    if id_partener:
        id_partener = int(id_partener)
        cursor.execute(_SQL_ONE, (id_partener,))
        stored = cursor.fetchone()
        if stored is None:
            raise _Refused("Partenerul nu mai există în baza de date.")
    tip = _text(stored["Tip"]) if stored else _TIP_NEW
    if not cf and tip != "2":
        raise _Refused("Codul fiscal al partenerului este obligatoriu.")
    # A legacy duplicate stays editable as long as its fiscal code is left alone; a Tip 2 partner has no code of its own.
    if tip != "2" and (stored is None or anaf.normalize_cf(stored["CodFiscal"]) != cf):
        _check_fiscal_code(cursor, cf, id_partener or None, unit_cf)

    # The supplier (plan §7): a NEW code is looked up in Furnizori, else asked at ANAF; a saved partner whose code did not change is only
    # looked up (a supplier another user created since), so a save never waits for ANAF again and again.
    id_furnizor, status = None, ""
    if accounts.may_have_supplier(tip, cod_fiscal, unit_cf):
        if stored is None or anaf.normalize_cf(stored["CodFiscal"]) != cf:
            id_furnizor, status = furnizori.ensure(cursor, cod_fiscal)
        else:
            id_furnizor = furnizori.id_of(cursor, cod_fiscal)
            status = "gasit" if id_furnizor else ""

    if stored is None:
        id_unitate = _unit_for_new(cursor, _text(partner.get("ss")))
        cursor.execute(_SQL_INSERT, (id_unitate, cod, denumire, cod_fiscal, adresa, tip, ascuns, id_furnizor))
        id_partener = int(cursor.lastrowid)
    else:
        cursor.execute(_SQL_UPDATE, (cod, denumire, cod_fiscal, adresa, ascuns, id_furnizor, id_partener))
    if id_furnizor:
        accounts.merge_into_supplier(cursor, id_partener, id_furnizor)
        _bind_same_code(cursor, id_furnizor, cod_fiscal, unit_cf, id_partener)
        # An internal partner's code links nothing: its name never spreads to other rows.
        if stored is not None:
            propagate_to_same_cf(cursor, id_partener, cod_fiscal, denumire, adresa)
    # Slice AV20-01: a code that is a valid CNP points at its person (any Tip); the row's own accounts go to the person.
    id_om = None if id_furnizor else persoane.link_partner(cursor, id_partener, cod_fiscal, denumire, adresa)
    return id_partener, accounts.owner_of_row(id_partener, id_furnizor, id_om), id_furnizor, status


def _save(cursor, body: dict, unit_cf: str, bic: dict) -> dict:
    partner = body.get("partner")
    if not isinstance(partner, dict):
        raise _Refused("Lipsesc datele partenerului.")
    id_partener, owner, id_furnizor, status = _save_partner_row(cursor, partner, unit_cf)

    kept = set()
    if "conturi" in body:
        kept = accounts.save_accounts(cursor, owner, body.get("conturi"), bic)
    elif "cont_iban" in partner:
        accounts.set_single_account(cursor, owner, partner.get("cont_iban"), partner.get("banca"), bic)

    # The codes belong to the supplier, as saved now (partner_links.py).
    supplier = furnizori.by_id(cursor, id_furnizor) if id_furnizor else None
    partner_links.save_codes(
        cursor, id_furnizor, supplier["cod_fiscal"] if supplier else "", body.get("coduri") or [], body.get("coduri_sterse") or [],
        body.get("legaturi_sterse") or [],
        lambda row, index: accounts.account_for_row(
            cursor, owner, row, f"Codurile de angajament, rândul {index}", bic))
    # Last: a code may just have been moved away from an account the operator removed.
    accounts.delete_accounts(cursor, owner, body.get("conturi_sterse"), kept)
    if "beneficiari" in body:
        partner_beneficiari.save(cursor, id_furnizor, body.get("beneficiari") or [])
    return {"id_partener": id_partener, "id_furnizor": id_furnizor, "furnizor_status": status}


@forexe_bp.route("/api/forexe/nomenclatoare/parteneri", methods=["POST"])
@require_session
def post_partener():
    """Adds or updates one partner and its codes, all or nothing."""
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return _json_utf8({"error": "Corp JSON lipsă sau nevalid."}, 400)

    db_name = g.session.db_name
    conn = None
    try:
        unit_cf, bic = _comun_lookups(db_name)
        conn = get_kbot_connection(db_name)
        conn.autocommit = False
        cursor = conn.cursor(dictionary=True, buffered=True)
        if not conn.in_transaction:
            conn.start_transaction()
        saved = _save(cursor, body, unit_cf, bic)
        conn.commit()
        logger.info("[forexe.parteneri_edit] %s: partner %s saved (supplier %s, %s)", db_name, saved["id_partener"],
                    saved["id_furnizor"], saved["furnizor_status"])
        return _json_utf8(saved, 200)
    except _Refused as e:
        _rollback(conn)
        return _json_utf8({"error": str(e)}, 400)
    except mysql.connector.IntegrityError as e:
        _rollback(conn)
        if e.errno == 1062:
            text = str(e)
            if "Parteneri_Conturi" in text:
                message = "Același cont apare de două ori la partener."
            elif "Parteneri_Angajamente" in text:
                message = "Același cod de angajament apare de două ori în codurile partenerului."
            elif "Parteneri_Beneficiari" in text:
                message = "Același beneficiar apare de două ori."
            else:
                message = "Există deja un partener cu acest cod în unitate."
            return _json_utf8({"error": message}, 409)
        logger.error("[forexe.parteneri_edit] save %s: %s", db_name, e, exc_info=True)
        return _json_utf8({"error": f"Eroare la salvarea partenerului: {e}"}, 500)
    except Exception as e:
        _rollback(conn)
        logger.error("[forexe.parteneri_edit] save %s: %s", db_name, e, exc_info=True)
        return _json_utf8({"error": f"Eroare la salvarea partenerului: {e}"}, 500)
    finally:
        if conn is not None:
            conn.close()


@forexe_bp.route("/api/forexe/nomenclatoare/parteneri/<int:id_partener>", methods=["DELETE"])
@require_session
def delete_partener(id_partener):
    """Deletes a partner that no document uses (the accounts kept on its row go with it, ON DELETE CASCADE)."""
    db_name = g.session.db_name
    conn = None
    try:
        unit_cf, _bic = _comun_lookups(db_name)
        conn = get_kbot_connection(db_name)
        conn.autocommit = False
        cursor = conn.cursor(dictionary=True, buffered=True)
        if not conn.in_transaction:
            conn.start_transaction()
        cursor.execute(_SQL_ONE_ACTIVE, (id_partener,))
        row = cursor.fetchone()
        if row is None:
            _rollback(conn)
            return _json_utf8({"error": "Partenerul nu mai există în baza de date."}, 404)
        # Slice 0122-03: refused when document rows still name this row by id, or when it is the LAST row of a
        # CodFiscal that documents use. Another row with the same CodFiscal keeps the supplier, so this one may go.
        by_cf = row["ByCf"] and not accounts.is_internal(row["Tip"], row["CodFiscal"], unit_cf)
        if row["ById"] or (by_cf and int(row["Altele"] or 0) == 0):
            _rollback(conn)
            return _json_utf8({"error": "Partenerul apare pe documente (DDF / ORD) și nu se poate "
                                        "șterge; bifați «Ascuns» ca să nu mai apară în liste."}, 409)
        cursor.execute(_SQL_DELETE, (id_partener,))
        conn.commit()
        logger.info("[forexe.parteneri_edit] %s: partner %s deleted", db_name, id_partener)
        return _json_utf8({"deleted": 1}, 200)
    except Exception as e:
        _rollback(conn)
        logger.error("[forexe.parteneri_edit] delete %s/%s: %s", db_name, id_partener, e, exc_info=True)
        return _json_utf8({"error": f"Eroare la ștergerea partenerului: {e}"}, 500)
    finally:
        if conn is not None:
            conn.close()


@forexe_bp.route("/api/forexe/nomenclatoare/parteneri/anaf/<cod_fiscal>", methods=["GET"])
@require_session
def get_partener_anaf(cod_fiscal):
    """Name and address of a fiscal code from ANAF, to pre-fill the partner (slice 0093)."""
    cf = anaf.normalize_cf(cod_fiscal)
    if not anaf.is_valid_cf(cf):
        return _json_utf8({"error": f"«{cod_fiscal}» nu este un cod fiscal valid."}, 400)
    try:
        found = anaf.lookup(cf)
        return _json_utf8({"cui": found["cui"], "denumire": found["denumire"],
                           "adresa": found["adresa"]}, 200)
    except anaf.AnafNotFound:
        return _json_utf8({"error": f"Codul fiscal {cf} nu a fost găsit la ANAF."}, 404)
    except anaf.AnafIncomplete:
        return _json_utf8({"error": f"ANAF nu întoarce denumirea pentru codul fiscal {cf}."}, 404)
    except anaf.AnafUnavailable as e:
        return _json_utf8({"error": f"Serverul ANAF nu răspunde acum ({e})."}, 502)
    except Exception as e:
        logger.error("[forexe.parteneri_edit] anaf %s: %s", cf, e, exc_info=True)
        return _json_utf8({"error": f"Eroare la căutarea la ANAF: {e}"}, 500)
