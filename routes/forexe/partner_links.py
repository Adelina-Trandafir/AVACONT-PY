# routes/forexe/partner_links.py
"""
Supplier <-> angajament links (slice 0121; keyed by the supplier of AVACONT_COMUN.Furnizori since slice AV19-05).

SLICE AV19-05: a link belongs to a SUPPLIER (Parteneri_Angajamente.IdFurnizor, unique with CodAng; CodFiscal stays as a plain column,
the supplier's code). Where this file says `cf` in the code that saves the codes, it is the KEY of the supplier. A partner without a
supplier has no angajament codes (H26): a hook that meets a fiscal code with no supplier skips it, and a request that names one is refused.
The older text below describes the same tables with the fiscal code as the key.

Two tables (sql/P121_01_parteneri_angajamente.sql), in the unit database of the session:

    Parteneri_Angajamente              IdLegAng, CodFiscal (normalized), CodAng        unique (CodFiscal, CodAng)
    Parteneri_Angajamente_Indicatori   IdLegInd, IdLegAng -> link (cascade), CodAI, CodInd, IdCont -> Parteneri_Conturi
                                                                                      unique (IdLegAng, CodAI)

Since slice AV19-01 an indicator links to ONE of the supplier's accounts (utils/partner_accounts.py) by its key; the window
and the JSON still show and send the account as text (`cont_bancar`).

WHY BY CodFiscal. `Parteneri` is per unit (unique IdUnitate + CodPartener) and one DC database holds several units; a link keyed
by the CUI belongs to the supplier, not to one unit's copy of it. `Parteneri` and `Parteneri_Coduri` are not touched here.

CodFiscal is written NORMALIZED and read normalized: `normalize_cui` below is the rule of the DDF (routes.efactura.primite_ubl
.normalize_cui, EfCui.Normalize in KBot.Migrator). It is a copy on purpose -- importing the efactura package from here would pull
all its blueprint modules. Change it in all places or in none.

No foreign key to FX_Angajamente / FX_Indicatori: a CodAI is read LEFT JOIN, and one missing from FX_Indicatori simply has no
classification. CodAI = CodAng + "-" + CodInd (the key of FX_Indicatori).

HOOKS (slice 0121-04). `ensure_link` / `ensure_for_partners` fill the link of a supplier with an angajament, and the
angajament's indicators (FX_Indicatori.CodAngajament), WHEN THEY ARE MISSING: they only insert, never change a row that exists
(IdCont, CodInd of a saved indicator stay as the operator left them) and never delete. They run inside the caller's
transaction, only when something is SAVED (never on a mere view):
  * the DDF's partner association: ddf_parteneri.sincronizeaza_parteneri (the editor's save) and adauga_parteneri (the Sumar
    button) -- every partner the save names gets the link with the DDF's angajament;
  * the pick of an angajament for a supplier (page «Receptii», slice 0121-05):

    POST   /api/forexe/parteneri/angajament
        { "cod_fiscal": "RO 123", "cod_angajament": "..." }
        -> 200 { "id_leg": n, "legatura_noua": bool, "indicatori_adaugati": k }
           400 no usable fiscal code / the tables are missing, 404 unknown angajament

    POST   /api/forexe/parteneri/angajament/scoate
        { "cod_fiscal": "RO 123", "cod_angajament": "..." }
        -> 200 { "sterse": 0|1 }       the link and, with it (ON DELETE CASCADE), its indicators. Page «Receptii», slice 0121-05.

A database that does not have the two tables yet (sql/P121_01_parteneri_angajamente.sql not run and synced) keeps working: the
hooks of the DDF save skip silently (logged once), the route answers with the file to run.
"""
import logging

from flask import current_app, g, request

from routes.auth.guard import require_session
from utils import furnizori
from utils.database import get_kbot_connection
from utils.partner_accounts import PartnerRefused, fiscal_sql, normalize_cui

from . import forexe_bp

logger = logging.getLogger(__name__)

FISIER_SQL = "sql/P121_01_parteneri_angajamente.sql"


# A request the operator can fix; the message is Romanian and goes to the `error` field. The account rules refuse with
# the same class. `normalize_cui` / `fiscal_sql` moved to utils.partner_accounts (AV19-01) and are re-exported here.
LinkRefused = PartnerRefused


def cod_ai(cod_ang: str, cod_ind: str) -> str:
    return f"{cod_ang}-{cod_ind}"


# Databases where both tables were found. Only a POSITIVE answer is remembered: the operator runs the DDL while the server is up.
_TABELE_PREZENTE = set()
_SQL_ARE_TABELE = (
    "SELECT COUNT(*) AS n FROM information_schema.TABLES WHERE TABLE_SCHEMA = %s "
    "AND TABLE_NAME IN ('Parteneri_Angajamente', 'Parteneri_Angajamente_Indicatori')"
)
_SQL_ANGAJAMENT_EXISTA = "SELECT 1 FROM FX_Angajamente WHERE CodAngajament = %s LIMIT 1"
_SQL_INDICATORI_ANGAJAMENT = "SELECT CodAI, CodIndicator FROM FX_Indicatori WHERE CodAngajament = %s ORDER BY CodAI"
_SQL_INDICATORI_LEGATURII = "SELECT CodAI FROM Parteneri_Angajamente_Indicatori WHERE IdLegAng = %s"
_SQL_IND_INSERT = "INSERT INTO Parteneri_Angajamente_Indicatori (IdLegAng, CodAI, CodInd) VALUES (%s, %s, %s)"
_SQL_LINK_INSERT = "INSERT INTO Parteneri_Angajamente (IdFurnizor, CodFiscal, CodAng) VALUES (%s, %s, %s)"


def tables_present(cursor, db_name: str) -> bool:
    """Does this database have both link tables? A failed probe counts as «absent»."""
    if db_name in _TABELE_PREZENTE:
        return True
    try:
        cursor.execute(_SQL_ARE_TABELE, (db_name,))
        present = int((cursor.fetchone() or {}).get("n") or 0) == 2
    except Exception:
        logger.warning("[forexe.partner_links] %s: the probe of the link tables failed; assumed absent",
                       db_name, exc_info=True)
        return False
    if present:
        _TABELE_PREZENTE.add(db_name)
    else:
        logger.warning("[forexe.partner_links] %s: the link tables are missing (run %s); links not written",
                       db_name, FISIER_SQL)
    return present


def ensure_link(cursor, cod_fiscal, cod_angajament) -> dict:
    """
    Makes sure the supplier with this fiscal code is linked to the angajament, and that the link holds every indicator of the
    angajament. Insert only: an existing link or indicator is left exactly as it is. The caller checked `tables_present`.

    Returns {"id_leg", "legatura_noua", "indicatori_adaugati"}, or None when the fiscal code has no supplier in Furnizori or the
    angajament code is empty (nothing to link).
    """
    supplier = furnizori.find(cursor, cod_fiscal)
    if supplier is not None and not furnizori.in_unit(cursor, supplier["id_furnizor"]):
        supplier = None   # only what the unit has: no partner here with this fiscal code = nothing to link
    cod_ang = _text(cod_angajament)
    if supplier is None or not cod_ang:
        return None
    cf = supplier["id_furnizor"]

    cursor.execute(_SQL_LINK_ID, (cf, cod_ang))
    row = cursor.fetchone()
    new_link = row is None
    if new_link:
        cursor.execute(_SQL_LINK_INSERT, (cf, supplier["cod_fiscal"], cod_ang))
        id_leg = int(cursor.lastrowid)
    else:
        id_leg = int(row["IdLegAng"])

    cursor.execute(_SQL_INDICATORI_LEGATURII, (id_leg,))
    have = {_text(r["CodAI"]).lower() for r in cursor.fetchall()}
    cursor.execute(_SQL_INDICATORI_ANGAJAMENT, (cod_ang,))
    added = 0
    for r in cursor.fetchall():
        key = _text(r["CodAI"])
        if not key or key.lower() in have:
            continue
        have.add(key.lower())
        cursor.execute(_SQL_IND_INSERT, (id_leg, key, _text(r["CodIndicator"]) or None))
        added += 1
    return {"id_leg": id_leg, "legatura_noua": new_link, "indicatori_adaugati": added}


def ensure_for_partners(cursor, db_name: str, cod_angajament, cods_fiscale) -> int:
    """
    The DDF hook: links every fiscal code of `cods_fiscale` to the angajament (see `ensure_link`). Skips silently when the
    database has no link tables, so a DDF save never depends on them. Returns how many links were NEW.
    """
    if not _text(cod_angajament) or not tables_present(cursor, db_name):
        return 0
    created = 0
    seen = set()
    for cod_fiscal in cods_fiscale:
        cf = normalize_cui(cod_fiscal)
        if not cf or cf in seen:
            continue
        seen.add(cf)
        result = ensure_link(cursor, cod_fiscal, cod_angajament)   # None: the code has no supplier, so no angajament codes (H26)
        if result is not None and result["legatura_noua"]:
            created += 1
    return created


# One row per indicator; a link with no indicator is one row with the I.* columns empty.
_SQL_READ = (
    "SELECT L.IdLegAng, L.IdFurnizor, L.CodFiscal, L.CodAng, I.IdLegInd, I.CodAI, I.CodInd, I.IdCont, K.IBAN, "
    "       F.IdClsf, C.Clsf, C.Denumire "
    "  FROM Parteneri_Angajamente L "
    "  LEFT JOIN Parteneri_Angajamente_Indicatori I ON I.IdLegAng = L.IdLegAng "
    "  LEFT JOIN Parteneri_Conturi K ON K.IdCont = I.IdCont "
    "  LEFT JOIN FX_Indicatori F ON F.CodAI = I.CodAI "
    "  LEFT JOIN Clasificatii C ON C.IDClsf = F.IdClsf "
    " ORDER BY L.IdFurnizor, L.CodAng, I.CodAI"
)
_SQL_IND_BY_ID = (
    "SELECT I.IdLegInd, I.IdLegAng, I.CodAI, L.CodAng "
    "  FROM Parteneri_Angajamente_Indicatori I JOIN Parteneri_Angajamente L ON L.IdLegAng = I.IdLegAng "
    " WHERE I.IdLegInd = %s AND L.IdFurnizor = %s"
)
_SQL_IND_DELETE = "DELETE FROM Parteneri_Angajamente_Indicatori WHERE IdLegInd = %s"
_SQL_IND_UPDATE = (
    "UPDATE Parteneri_Angajamente_Indicatori SET IdLegAng = %s, CodAI = %s, CodInd = %s, IdCont = %s WHERE IdLegInd = %s"
)
_SQL_IND_PARK = "UPDATE Parteneri_Angajamente_Indicatori SET CodAI = %s WHERE IdLegInd = %s"
_SQL_IND_IDS_OF_LINK = "SELECT IdLegInd FROM Parteneri_Angajamente_Indicatori WHERE IdLegAng = %s"
_SQL_LINK_RENAME = "UPDATE Parteneri_Angajamente SET CodAng = %s WHERE IdLegAng = %s AND IdFurnizor = %s"
_SQL_IND_UPSERT = (
    "INSERT INTO Parteneri_Angajamente_Indicatori (IdLegAng, CodAI, CodInd, IdCont) VALUES (%s, %s, %s, %s) "
    "ON DUPLICATE KEY UPDATE CodInd = VALUES(CodInd), IdCont = VALUES(IdCont)"
)
_SQL_LINK_UPSERT = (
    "INSERT INTO Parteneri_Angajamente (IdFurnizor, CodFiscal, CodAng) VALUES (%s, %s, %s) "
    "ON DUPLICATE KEY UPDATE IdLegAng = IdLegAng"
)
_SQL_LINK_ID = "SELECT IdLegAng FROM Parteneri_Angajamente WHERE IdFurnizor = %s AND CodAng = %s"
_SQL_LINK_OF = "SELECT IdLegAng, CodAng FROM Parteneri_Angajamente WHERE IdLegAng = %s AND IdFurnizor = %s"
# Only a link with no indicator left may go (an indicator added by someone else in the meantime keeps it).
_SQL_LINK_DELETE_EMPTY = (
    "DELETE FROM Parteneri_Angajamente WHERE IdLegAng = %s AND IdFurnizor = %s "
    "AND NOT EXISTS (SELECT 1 FROM Parteneri_Angajamente_Indicatori I WHERE I.IdLegAng = Parteneri_Angajamente.IdLegAng)"
)


def _text(value) -> str:
    return "" if value is None else str(value).strip()


def read_links(cursor) -> dict:
    """Every link of the database as {IdFurnizor: [row, ...]} (the window's «Coduri angajament»)."""
    cursor.execute(_SQL_READ)
    result = {}
    for r in cursor.fetchall():
        has_indicator = r["IdLegInd"] is not None
        result.setdefault(int(r["IdFurnizor"]), []).append({
            "id": int(r["IdLegInd"]) if has_indicator else None,
            "id_leg": int(r["IdLegAng"]),
            # 0 = unknown, never null: the client before slice 0121 (App 1.1.2.4) reads "id_clsf" into a plain Integer.
            "id_clsf": int(r["IdClsf"]) if r["IdClsf"] is not None else 0,
            "clsf": _text(r["Clsf"]),
            "denumire_clsf": _text(r["Denumire"]),
            "cont_bancar": _text(r["IBAN"]),
            "id_cont": int(r["IdCont"]) if r["IdCont"] is not None else None,
            "cod_ang": _text(r["CodAng"]),
            "cod_ind": _text(r["CodInd"]),
        })
    return result


def _field(row: dict, key: str, label: str, index: int) -> str:
    value = _text(row.get(key))
    if len(value) > 255:
        raise LinkRefused(f"Codurile de angajament, rândul {index}: «{label}» are peste 255 de caractere.")
    return value


def _as_int(value):
    try:
        return int(value) if value else None
    except (TypeError, ValueError):
        return None


def _rename_links(cursor, cf: str, prepared) -> None:
    """A link whose rows all took another angajament code is renamed in place (IdLegAng kept) when that code has no link of the supplier
    yet. A link that holds an indicator the grid did not send is left alone: only the rows move away from it."""
    by_leg = {}
    for p in prepared:
        if p["old_leg"]:
            by_leg.setdefault(p["old_leg"], []).append(p)
    pending = {}
    for leg, group in by_leg.items():
        cursor.execute(_SQL_LINK_OF, (leg, cf))
        link = cursor.fetchone()
        if link is None or any(p["cod_ang"].lower() == _text(link["CodAng"]).lower() for p in group):
            continue
        cursor.execute(_SQL_IND_IDS_OF_LINK, (leg,))
        if {int(r["IdLegInd"]) for r in cursor.fetchall()} <= {p["id"] for p in group if p["id"]}:
            pending[leg] = group[0]["cod_ang"]
    renamed = True
    while pending and renamed:   # a chain (A takes the code B leaves) frees the codes one after another
        renamed = False
        for leg, cod_ang in list(pending.items()):
            cursor.execute(_SQL_LINK_ID, (cf, cod_ang))
            if cursor.fetchone() is None:
                cursor.execute(_SQL_LINK_RENAME, (cod_ang, leg, cf))
                del pending[leg]
                renamed = True


def save_codes(cursor, cf: int, cf_text: str, rows, deleted_inds, deleted_legs, account_of=None) -> None:
    """
    Writes the «Coduri angajament» of the supplier with the key `cf` (IdFurnizor; `cf_text` is its fiscal code, written in the new
    links), inside the caller's transaction. `cf` None = the partner has no supplier: only an empty save is accepted.

    rows          every row the grid shows: {id (IdLegInd) | None, id_leg, cod_ang, cod_ind, cont_bancar, id_cont}
    deleted_inds  IdLegInd of saved indicators removed in the window
    deleted_legs  IdLegAng of saved links with no indicator removed in the window
    account_of    (row, index) -> IdCont | None: the supplier's account a row names (slice AV19-01); None = no rows
                  may carry an account

    Everything touched is checked against `cf`: an id of another supplier is ignored (deletes) or refused (rows).

    Slice AV04-01 -- data is never changed by deleting it and creating it again:
      * a saved row the window changed is UPDATED on its own key (IdLegInd), whatever changed (angajament, indicator, bank account);
      * an angajament code changed on every row of a link renames the link (IdLegAng kept) when the new code has no link yet; otherwise
        the rows move, with their own keys, to the link of the new code;
      * only what the operator removed is deleted: a row removed in the window, an indicator whose code was cleared, a link left with
        no indicator that no row of the grid names any more.
    """
    if not isinstance(rows, list):
        raise LinkRefused("Lista codurilor de angajament nu are forma așteptată.")
    for name, value in (("coduri_sterse", deleted_inds), ("legaturi_sterse", deleted_legs)):
        if not isinstance(value, list):
            raise LinkRefused(f"Lista {name} nu are forma așteptată.")
    if (rows or deleted_inds or deleted_legs) and not cf:
        raise LinkRefused("Codurile de angajament se leagă de furnizor; partenerul nu are furnizor (rulați «Sincronizează ANAF» pe el).")

    touched = set()  # IdLegAng of links that may be left empty

    for raw_id in deleted_inds:
        cursor.execute(_SQL_IND_BY_ID, (int(raw_id), cf))
        old = cursor.fetchone()
        if old is not None:
            cursor.execute(_SQL_IND_DELETE, (int(old["IdLegInd"]),))
            touched.add(int(old["IdLegAng"]))
    for raw_id in deleted_legs:
        cursor.execute(_SQL_LINK_DELETE_EMPTY, (int(raw_id), cf))

    # Pass 1: read and check every row; nothing is written yet.
    prepared = []
    seen = set()
    seen_ids = set()
    final_angs = set()
    for index, row in enumerate(rows, start=1):
        if not isinstance(row, dict):
            raise LinkRefused(f"Codurile de angajament, rândul {index} nu are forma așteptată.")
        cod_ang = _field(row, "cod_ang", "Cod ang.", index)
        cod_ind = _field(row, "cod_ind", "Cod ind.", index)
        _field(row, "cont_bancar", "Cont bancar asociat", index)
        if not cod_ang:
            raise LinkRefused(f"Codurile de angajament, rândul {index}: completați «Cod ang.».")
        key = (cod_ang.lower(), cod_ind.lower())
        if key in seen:
            raise LinkRefused(f"Codurile de angajament, rândul {index}: {cod_ai(cod_ang, cod_ind) if cod_ind else cod_ang} "
                              f"apare de două ori.")
        seen.add(key)
        final_angs.add(cod_ang.lower())

        id_ind = _as_int(row.get("id"))
        old_ai, old_leg = "", None
        if id_ind:
            if id_ind in seen_ids:
                raise LinkRefused(f"Codurile de angajament, rândul {index}: același rând este trimis de două ori.")
            seen_ids.add(id_ind)
            cursor.execute(_SQL_IND_BY_ID, (id_ind, cf))
            old = cursor.fetchone()
            if old is None:
                raise LinkRefused(f"Codurile de angajament, rândul {index}: rândul nu mai există în baza de date "
                                  f"(a fost schimbat în altă parte). Reîncărcați partenerul.")
            old_ai, old_leg = _text(old["CodAI"]), int(old["IdLegAng"])
        else:
            leg_id = _as_int(row.get("id_leg"))
            if leg_id:
                cursor.execute(_SQL_LINK_OF, (leg_id, cf))
                if cursor.fetchone() is not None:
                    old_leg = leg_id
        if old_leg:
            touched.add(old_leg)
        prepared.append({"index": index, "cod_ang": cod_ang, "cod_ind": cod_ind, "row": row, "id": id_ind, "old_ai": old_ai,
                         "old_leg": old_leg})

    # An indicator whose code the operator cleared goes: the row stays as the angajament alone.
    for p in prepared:
        if p["id"] and not p["cod_ind"]:
            cursor.execute(_SQL_IND_DELETE, (p["id"],))

    _rename_links(cursor, cf, prepared)

    # Two rows may swap codes: every indicator that changes its code is first parked under a code of its own.
    for p in prepared:
        if p["id"] and p["cod_ind"] and p["old_ai"].lower() != cod_ai(p["cod_ang"], p["cod_ind"]).lower():
            cursor.execute(_SQL_IND_PARK, ("~%d" % p["id"], p["id"]))

    # Pass 2: the links and indicators the grid shows.
    for p in prepared:
        cursor.execute(_SQL_LINK_UPSERT, (cf, cf_text, p["cod_ang"]))
        cursor.execute(_SQL_LINK_ID, (cf, p["cod_ang"]))
        leg = int(cursor.fetchone()["IdLegAng"])
        if not p["cod_ind"]:
            continue
        key = cod_ai(p["cod_ang"], p["cod_ind"])
        id_cont = account_of(p["row"], p["index"]) if account_of is not None else None
        if not p["id"]:
            cursor.execute(_SQL_IND_UPSERT, (leg, key, p["cod_ind"], id_cont))
            continue
        try:
            cursor.execute(_SQL_IND_UPDATE, (leg, key, p["cod_ind"], id_cont, p["id"]))
        except Exception as ex:
            if getattr(ex, "errno", None) == 1062:   # a row the window did not show already has this code
                raise LinkRefused(f"Codurile de angajament, rândul {p['index']}: {key} există deja (a fost adăugat în altă parte). "
                                  f"Reîncărcați partenerul.") from ex
            raise

    for leg in touched:
        cursor.execute(_SQL_LINK_OF, (leg, cf))
        link = cursor.fetchone()
        if link is not None and _text(link["CodAng"]).lower() not in final_angs:
            cursor.execute(_SQL_LINK_DELETE_EMPTY, (leg, cf))


def _json_utf8(payload, status):
    """A JSON response with LITERAL diacritics (ensure_ascii=False)."""
    import json
    body = json.dumps(payload, ensure_ascii=False, default=str)
    return current_app.response_class(body, status=status, mimetype="application/json")


def _rollback(conn):
    if conn is None:
        return
    try:
        conn.rollback()
    except Exception:
        logger.warning("[forexe.partner_links] rollback failed", exc_info=True)


@forexe_bp.route("/api/forexe/parteneri/angajament", methods=["POST"])
@require_session
def post_partener_angajament():
    """Links a supplier (by fiscal code) to an angajament and fills the angajament's indicators when missing."""
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return _json_utf8({"error": "Corp JSON lipsă sau nevalid."}, 400)
    cod_fiscal = _text(body.get("cod_fiscal"))
    cod_angajament = _text(body.get("cod_angajament"))
    if not normalize_cui(cod_fiscal):
        return _json_utf8({"error": "Codul fiscal al furnizorului lipsește."}, 400)
    if not cod_angajament:
        return _json_utf8({"error": "Codul angajamentului lipsește."}, 400)

    db_name = g.session.db_name
    conn = None
    try:
        conn = get_kbot_connection(db_name)
        conn.autocommit = False
        cursor = conn.cursor(dictionary=True, buffered=True)
        if not conn.in_transaction:
            conn.start_transaction()
        if not tables_present(cursor, db_name):
            _rollback(conn)
            return _json_utf8({"error": "Tabelele legăturilor furnizor–angajament nu există pe această bază. "
                                        f"Rulați {FISIER_SQL}."}, 400)
        cursor.execute(_SQL_ANGAJAMENT_EXISTA, (cod_angajament,))
        if cursor.fetchone() is None:
            _rollback(conn)
            return _json_utf8({"error": f"Angajamentul «{cod_angajament}» nu există în baza de date."}, 404)
        result = ensure_link(cursor, cod_fiscal, cod_angajament)
        if result is None:
            _rollback(conn)
            return _json_utf8({"error": "Nu există în Parteneri un partener cu acest cod fiscal; adăugați-l întâi în «Parteneri», apoi alegeți din nou angajamentul."}, 400)
        conn.commit()
        logger.info("[forexe.partner_links] %s: cod=%s link=%s new=%s indicators=%s", db_name, cod_angajament,
                    result["id_leg"], result["legatura_noua"], result["indicatori_adaugati"])
        return _json_utf8(result, 200)
    except Exception as e:
        _rollback(conn)
        logger.error("[forexe.partner_links] link %s/%s: %s", db_name, cod_angajament, e, exc_info=True)
        return _json_utf8({"error": f"Eroare la legarea furnizorului de angajament: {e}"}, 500)
    finally:
        if conn is not None:
            conn.close()


@forexe_bp.route("/api/forexe/parteneri/angajament/scoate", methods=["POST"])
@require_session
def post_scoate_partener_angajament():
    """Removes the link of a supplier (by fiscal code) with an angajament, with its indicators."""
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return _json_utf8({"error": "Corp JSON lipsă sau nevalid."}, 400)
    cod_fiscal = _text(body.get("cod_fiscal"))
    cod_angajament = _text(body.get("cod_angajament"))
    if not normalize_cui(cod_fiscal):
        return _json_utf8({"error": "Codul fiscal al furnizorului lipsește."}, 400)
    if not cod_angajament:
        return _json_utf8({"error": "Codul angajamentului lipsește."}, 400)

    db_name = g.session.db_name
    conn = None
    try:
        conn = get_kbot_connection(db_name)
        conn.autocommit = False
        cursor = conn.cursor(dictionary=True, buffered=True)
        if not conn.in_transaction:
            conn.start_transaction()
        if not tables_present(cursor, db_name):
            _rollback(conn)
            return _json_utf8({"error": "Tabelele legăturilor furnizor–angajament nu există pe această bază. "
                                        f"Rulați {FISIER_SQL}."}, 400)
        cf = furnizori.id_in_unit(cursor, cod_fiscal)
        removed = 0
        if cf is not None:
            cursor.execute("DELETE FROM Parteneri_Angajamente WHERE IdFurnizor = %s AND CodAng = %s", (cf, cod_angajament))
            removed = cursor.rowcount
        conn.commit()
        logger.info("[forexe.partner_links] %s: cod=%s link removed=%s", db_name, cod_angajament, removed)
        return _json_utf8({"sterse": removed}, 200)
    except Exception as e:
        _rollback(conn)
        logger.error("[forexe.partner_links] unlink %s/%s: %s", db_name, cod_angajament, e, exc_info=True)
        return _json_utf8({"error": f"Eroare la scoaterea legăturii: {e}"}, 500)
    finally:
        if conn is not None:
            conn.close()
