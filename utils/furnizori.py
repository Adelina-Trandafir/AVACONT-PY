"""
furnizori.py -- the suppliers of AVACONT_COMUN.Furnizori (slice AV19-05, plan docs/PLANS/PLAN_FURNIZORI.md).

A supplier is a fiscal code that ANAF knows, kept ONCE for all the institutions: IdFurnizor, CodFiscal (digits only, no leading «RO»,
no leading zeros; unique), Denumire, Adresa, DataSincronizare and RaspunsAnaf (the entry ANAF sent, JSON). A partner row (Parteneri)
points at its supplier by Parteneri.IdFurnizor; NULL = no supplier (internal partner, scholarship beneficiary, person, a code ANAF
does not know). The table is written through the unit database's own connection, in the caller's transaction, by its qualified name.

THE NEW SUPPLIER (plan §7, H2, H10, H11). `ensure` looks the code up in Furnizori; when it is not there it asks ANAF, and a firm that
ANAF returns is written with ANAF's data. Two users saving the same supplier at once get one row: the unique key makes the second
INSERT take the id of the first, without touching its data. A code ANAF does not return as a firm (unknown, incomplete, service
down) gives no supplier: the caller keeps the local partner row only, and «Sincronizeaza ANAF» binds it later (H20).

THE ANSWER IS KEPT (H33). While the stored answer is younger than a month it is used instead of asking ANAF again.

Every function takes a DICTIONARY cursor and runs inside the caller's transaction.
"""
import json
import logging

from routes.inregistrare import anaf

logger = logging.getLogger(__name__)

TABLE = "AVACONT_COMUN.Furnizori"

_COLUMNS = "IdFurnizor, CodFiscal, Denumire, Adresa, DataSincronizare, RaspunsAnaf"
# «sub o luna»: an answer younger than this is not asked again.
_FRESH = "(RaspunsAnaf IS NOT NULL AND DataSincronizare IS NOT NULL AND DataSincronizare >= NOW() - INTERVAL 30 DAY)"


def _text(value) -> str:
    return "" if value is None else str(value).strip()


def cf_furnizor(raw) -> str:
    """The code as Furnizori keeps it: «RO» and spaces dropped, digits only, no leading zeros, 2 to 10 digits; '' otherwise
    (a CNP, a foreign code and plain text are not suppliers)."""
    text = _text(raw).upper().replace(" ", "")
    if text.startswith("RO"):
        text = text[2:]
    if not text.isdigit():
        return ""
    text = text.lstrip("0")
    return text if anaf.MIN_CF_DIGITS <= len(text) <= anaf.MAX_CF_DIGITS else ""


def _supplier(row) -> dict:
    return {
        "id_furnizor": int(row["IdFurnizor"]),
        "cod_fiscal": _text(row["CodFiscal"]),
        "denumire": _text(row["Denumire"]),
        "adresa": _text(row["Adresa"]),
        "sincronizat": row["DataSincronizare"].strftime("%Y-%m-%d %H:%M:%S") if row["DataSincronizare"] is not None else None,
    }


def find(cursor, raw_code):
    """The supplier with this fiscal code (any way of writing it), as a dictionary, or None."""
    cf = cf_furnizor(raw_code)
    if not cf:
        return None
    cursor.execute(f"SELECT {_COLUMNS}, {_FRESH} AS Proaspat FROM {TABLE} WHERE CodFiscal = %s", (cf,))
    rows = cursor.fetchall()
    if not rows:
        return None
    found = _supplier(rows[0])
    found["proaspat"] = bool(rows[0]["Proaspat"])
    found["raspuns"] = rows[0]["RaspunsAnaf"]
    return found


def id_of(cursor, raw_code):
    """IdFurnizor of this fiscal code, or None."""
    cf = cf_furnizor(raw_code)
    if not cf:
        return None
    cursor.execute(f"SELECT IdFurnizor FROM {TABLE} WHERE CodFiscal = %s", (cf,))
    rows = cursor.fetchall()
    return int(rows[0]["IdFurnizor"]) if rows else None


_IN_UNIT = "IdFurnizor IN (SELECT IdFurnizor FROM Parteneri WHERE IdFurnizor IS NOT NULL)"


def id_in_unit(cursor, raw_code):
    """IdFurnizor of this fiscal code ONLY when a partner of the CURRENT unit (the database of the cursor) has it, else None.
    The readers (E-Factura, contare, operations, ORD, VERCON) use this one: what exists in Furnizori but not in the unit does not exist for them."""
    cf = cf_furnizor(raw_code)
    if not cf:
        return None
    cursor.execute(f"SELECT IdFurnizor FROM {TABLE} WHERE CodFiscal = %s AND {_IN_UNIT}", (cf,))
    rows = cursor.fetchall()
    return int(rows[0]["IdFurnizor"]) if rows else None


def in_unit(cursor, id_furnizor) -> bool:
    """True when a partner of the current unit has this supplier."""
    cursor.execute("SELECT 1 FROM Parteneri WHERE IdFurnizor = %s LIMIT 1", (id_furnizor,))
    return cursor.fetchone() is not None


def by_id(cursor, id_furnizor):
    """The supplier with this key as a dictionary, or None."""
    cursor.execute(f"SELECT {_COLUMNS} FROM {TABLE} WHERE IdFurnizor = %s", (id_furnizor,))
    rows = cursor.fetchall()
    return _supplier(rows[0]) if rows else None


def all_suppliers(cursor) -> dict:
    """{IdFurnizor: supplier} of the whole table (lists of many partners)."""
    cursor.execute(f"SELECT {_COLUMNS} FROM {TABLE}")
    return {int(r["IdFurnizor"]): _supplier(r) for r in cursor.fetchall()}


def _ask(cf: str):
    """(fields, entry) of ANAF, or (None, reason) with reason 'negasit' / 'incomplet' / 'indisponibil'."""
    try:
        return anaf.lookup(cf, with_entry=True), None
    except anaf.AnafNotFound:
        return None, "negasit"
    except anaf.AnafIncomplete:
        return None, "incomplet"
    except anaf.AnafUnavailable as e:
        logger.warning("[furnizori] ANAF did not answer for %s: %s", cf, e)
        return None, "indisponibil"


def _cut(value) -> str:
    return _text(value)[:255]


def _insert(cursor, cf: str, fields: dict, entry) -> int:
    """The row of this code, written with ANAF's data when it is new. A row another user wrote first is taken as it is."""
    cursor.execute(
        f"INSERT INTO {TABLE} (CodFiscal, Denumire, Adresa, DataSincronizare, RaspunsAnaf) VALUES (%s, %s, %s, NOW(), %s) "
        "ON DUPLICATE KEY UPDATE IdFurnizor = LAST_INSERT_ID(IdFurnizor)",
        (cf, _cut(fields["denumire"]), _cut(fields["adresa"]) or None, json.dumps(entry, ensure_ascii=False)))
    return int(cursor.lastrowid)


def write_from_answer(cursor, raw_code, fields: dict, entry) -> int:
    """The supplier written (or refreshed) with an ANAF answer the caller already has: another place that asked ANAF itself (VERCON)
    does not ask twice. Returns IdFurnizor."""
    cf = cf_furnizor(raw_code)
    if not cf:
        raise ValueError("cod fiscal care nu este al unei firme")
    cursor.execute(
        f"INSERT INTO {TABLE} (CodFiscal, Denumire, Adresa, DataSincronizare, RaspunsAnaf) VALUES (%s, %s, %s, NOW(), %s) "
        "ON DUPLICATE KEY UPDATE IdFurnizor = LAST_INSERT_ID(IdFurnizor), Denumire = VALUES(Denumire), Adresa = VALUES(Adresa), "
        "DataSincronizare = NOW(), RaspunsAnaf = VALUES(RaspunsAnaf)",
        (cf, _cut(fields["denumire"]), _cut(fields["adresa"]) or None, json.dumps(entry, ensure_ascii=False)))
    return int(cursor.lastrowid)


def ensure(cursor, raw_code):
    """
    The supplier of this code: from Furnizori when it is there; else asked at ANAF and written. Returns (IdFurnizor, status):
      (id, 'gasit')   already in Furnizori          (id, 'nou')      written now
      (None, 'cod_invalid' | 'negasit' | 'incomplet' | 'indisponibil')   no supplier; the caller keeps the partner row only.
    """
    cf = cf_furnizor(raw_code)
    if not cf:
        return None, "cod_invalid"
    id_furnizor = id_of(cursor, cf)
    if id_furnizor is not None:
        return id_furnizor, "gasit"
    result, reason = _ask(cf)
    if result is None:
        return None, reason
    fields, entry = result
    return _insert(cursor, cf, fields, entry), "nou"


def synchronize(cursor, raw_code):
    """
    «Sincronizeaza ANAF»: the data of the supplier of this code are read again, unless the stored answer is younger than a month.
    Returns (supplier dictionary | None, status): 'ok' (read now, or the stored answer used), 'cod_invalid', 'negasit',
    'incomplet' or 'indisponibil'. A supplier that is not in Furnizori yet is written. Only a firm ANAF returns changes the table.
    """
    cf = cf_furnizor(raw_code)
    if not cf:
        return None, "cod_invalid"
    stored = find(cursor, cf)
    if stored is not None and stored["proaspat"]:
        stored.pop("raspuns", None)
        return stored, "ok"
    result, reason = _ask(cf)
    if result is None:
        return None, reason
    fields, entry = result
    if stored is None:
        id_furnizor = _insert(cursor, cf, fields, entry)
    else:
        id_furnizor = stored["id_furnizor"]
        cursor.execute(
            f"UPDATE {TABLE} SET Denumire = %s, Adresa = %s, DataSincronizare = NOW(), RaspunsAnaf = %s WHERE IdFurnizor = %s",
            (_cut(fields["denumire"]), _cut(fields["adresa"]) or None, json.dumps(entry, ensure_ascii=False), id_furnizor))
    return by_id(cursor, id_furnizor), "ok"
