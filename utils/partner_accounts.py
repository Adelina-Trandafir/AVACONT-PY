"""
partner_accounts.py -- the bank accounts of the partners (slice AV19-01, table Parteneri_Conturi; owner by supplier since AV19-05,
by person since AV20-01).
Plans: docs/PLANS/PLAN_FURNIZORI.md (§5), docs/PLANS/PLAN_AV_BURSE.md (§5.3). Structure: sql/AV19_04_01_conturi_furnizor.sql,
sql/AV20_01_01_persoane.sql.

OWNER. An account belongs to exactly one of:
  * a supplier (IdFurnizor, AVACONT_COMUN.Furnizori), shared by every partner row that has it (the same firm in several units);
  * a natural person (IdOm, Persoane of the unit database), shared by every partner code of that CNP (utils/persoane.py);
  * one partner row (IdPartener), for the codes with neither (internal partners, a code ANAF does not know, a person without a
    valid CNP).
When a code later receives its supplier or its person, the accounts of the row go to it (`merge_into_supplier` /
`merge_into_person`); an IBAN the owner already has stays once and the indicators that used the double row move to the one that
stays.

READING needs no unit code: the accounts of a partner row are its own plus its supplier's or its person's.

THE ACCOUNT PROPOSED where one account is asked for (`default_account`): the one marked «implicit»; else the only one; else none --
the operator chooses.

Every function takes a DICTIONARY cursor of the unit database and runs inside the caller's transaction.
"""
import re

from utils import furnizori

TABLE = "Parteneri_Conturi"
SQL_FILE = "sql/AV19_04_01_conturi_furnizor.sql"

_IBAN = re.compile(r"^[A-Z]{2}[0-9]{2}[A-Z0-9]{11,30}$")


class PartnerRefused(ValueError):
    """A request the operator can fix; the message is Romanian and goes to the `error` field."""


class Owner:
    """Whose accounts: `id_furnizor` (a supplier), `id_om` (a person) or `id_partener` (one partner row), exactly one."""

    __slots__ = ("id_furnizor", "id_om", "id_partener")

    def __init__(self, id_furnizor: int = None, id_partener: int = None, id_om: int = None):
        self.id_furnizor = id_furnizor or None
        self.id_om = None if self.id_furnizor else (id_om or None)
        self.id_partener = None if (self.id_furnizor or self.id_om) else id_partener

    def where(self, alias: str = "") -> tuple:
        """(condition, parameters) selecting this owner's rows."""
        prefix = alias + "." if alias else ""
        if self.id_furnizor:
            return prefix + "IdFurnizor = %s", (self.id_furnizor,)
        if self.id_om:
            return prefix + "IdOm = %s", (self.id_om,)
        return prefix + "IdPartener = %s", (self.id_partener,)

    def _key(self) -> tuple:
        return self.id_furnizor, self.id_om, self.id_partener

    def __eq__(self, other):
        return isinstance(other, Owner) and self._key() == other._key()

    def __hash__(self):
        return hash(self._key())


def _text(value) -> str:
    return "" if value is None else str(value).strip()


def normalize_cui(value) -> str:
    """Letters and digits only, upper case, a leading «RO» before digits dropped (the same rule as
    routes.efactura.primite_ubl.normalize_cui and EfCui.Normalize in KBot.Migrator: change all or none). It is the code the DDF and the
    ORD keep in CodPartener; the supplier's own code is `furnizori.cf_furnizor`."""
    cleaned = "".join(ch for ch in str(value or "") if ch.isalnum()).upper()
    if len(cleaned) > 2 and cleaned.startswith("RO") and cleaned[2].isdigit():
        cleaned = cleaned[2:]
    return cleaned


def fiscal_sql(expression: str) -> str:
    """The SQL form of `normalize_cui` for a column or expression."""
    clean = "UPPER(REGEXP_REPLACE(COALESCE(" + expression + ", ''), '[^A-Za-z0-9]', ''))"
    return "(CASE WHEN " + clean + " REGEXP '^RO[0-9]' THEN SUBSTRING(" + clean + ", 3) ELSE " + clean + " END)"


def compact(value) -> str:
    """An account as it is stored: no spaces, upper case."""
    return "".join(str(value or "").split()).upper()


def is_iban(iban: str) -> bool:
    """The shape of an IBAN: 2 letters, 2 digits, 11 to 30 letters or digits."""
    return bool(_IBAN.match(iban or ""))


def check_digits_ok(iban: str) -> bool:
    """The ISO 13616 check: the first four characters go to the end, letters become 10..35, the number mod 97 is 1."""
    moved = iban[4:] + iban[:4]
    return int("".join(str(int(ch, 36)) for ch in moved)) % 97 == 1


def bank_from_iban(iban, bic: dict) -> str:
    """The bank of a Romanian IBAN (RO + 2 check digits + 4-letter BIC code), or ''."""
    value = compact(iban)
    if len(value) < 8:
        return ""
    return (bic or {}).get(value[4:8], "")


def read_bic(cursor) -> dict:
    """{BIC code: bank name} from AVACONT_COMUN."""
    cursor.execute("SELECT Cod, Banca FROM AVACONT_COMUN.BIC")
    return {_text(r["Cod"]).upper(): _text(r["Banca"]) for r in cursor.fetchall() if _text(r["Cod"])}


def unit_cui(cursor, db_name: str) -> str:
    """The unit's own code, normalized: the one it filled in (AVACONT_COMUN.Unitati_Date), else Unitati.CF; '' when neither."""
    for sql in ("SELECT CodFiscal AS cf FROM AVACONT_COMUN.Unitati_Date WHERE DC = %s",
                "SELECT CF AS cf FROM AVACONT_COMUN.Unitati WHERE DC = %s"):
        cursor.execute(sql, (db_name,))
        rows = cursor.fetchall()
        found = normalize_cui(rows[0]["cf"]) if rows else ""
        if found:
            return found
    return ""


def is_internal(tip, cod_fiscal, unit_cf: str) -> bool:
    """An internal partner: Tip 2, or the unit's own code written as its fiscal code (older rows of another Tip)."""
    cf = normalize_cui(cod_fiscal)
    return _text(tip) == "2" or bool(cf and cf == unit_cf)


def may_have_supplier(tip, cod_fiscal, unit_cf: str) -> bool:
    """Only a partner of Tip 1 with a code that is not the unit's own can have a supplier (plan §4)."""
    return _text(tip) == "1" and not is_internal(tip, cod_fiscal, unit_cf) and bool(furnizori.cf_furnizor(cod_fiscal))


def owner_of_row(id_partener: int, id_furnizor, id_om=None) -> Owner:
    """Who the accounts of this partner row belong to: its supplier, else its person, else the row."""
    return Owner(id_furnizor=id_furnizor, id_partener=id_partener, id_om=id_om)


# ---------------------------------------------------------------------------------------------
# reading
# ---------------------------------------------------------------------------------------------
_COLUMNS = "C.IdCont, C.IdFurnizor, C.IdOm, C.IdPartener, C.IBAN, C.Banca, C.Implicit"


def _account(row) -> dict:
    return {"id_cont": int(row["IdCont"]), "iban": _text(row["IBAN"]), "banca": _text(row["Banca"]),
            "implicit": bool(row["Implicit"])}


def _unique(rows) -> list:
    """One entry per IBAN, by IdCont; when the same IBAN is both on the supplier (or the person) and on the row, the supplier's
    (or the person's) one is kept."""
    by_iban = {}
    for row in sorted(rows, key=lambda r: (r["IdFurnizor"] is None, r["IdOm"] is None, int(r["IdCont"]))):
        by_iban.setdefault(_text(row["IBAN"]), row)
    return [_account(r) for r in sorted(by_iban.values(), key=lambda r: int(r["IdCont"]))]


def default_account(accounts: list):
    """The account proposed: marked «implicit», else the only one, else None."""
    marked = sorted((a for a in accounts if a["implicit"]), key=lambda a: a["iban"])
    if marked:
        return marked[0]
    return accounts[0] if len(accounts) == 1 else None


class AccountBook:
    """Every account of the database, read once, for lists of many partners."""

    def __init__(self, cursor):
        cursor.execute(f"SELECT {_COLUMNS} FROM {TABLE} C ORDER BY C.IdCont")
        self._by_supplier, self._by_person, self._by_partner = {}, {}, {}
        for row in cursor.fetchall():
            if row["IdFurnizor"] is not None:
                self._by_supplier.setdefault(int(row["IdFurnizor"]), []).append(row)
            elif row["IdOm"] is not None:
                self._by_person.setdefault(int(row["IdOm"]), []).append(row)
            else:
                self._by_partner.setdefault(int(row["IdPartener"]), []).append(row)
        cursor.execute("SELECT IdPartener, IdFurnizor, IdOm FROM Parteneri WHERE IdFurnizor IS NOT NULL OR IdOm IS NOT NULL")
        self._supplier_of, self._person_of = {}, {}
        for r in cursor.fetchall():
            if r["IdFurnizor"] is not None:
                self._supplier_of[int(r["IdPartener"])] = int(r["IdFurnizor"])
            if r["IdOm"] is not None:
                self._person_of[int(r["IdPartener"])] = int(r["IdOm"])

    def of_partner(self, id_partener, tip=None, cod_fiscal=None) -> list:
        """The accounts of a partner row: its own and its supplier's or its person's (`tip` and `cod_fiscal` are not needed
        any more)."""
        rows = list(self._by_partner.get(int(id_partener), [])) if id_partener else []
        supplier = self._supplier_of.get(int(id_partener)) if id_partener else None
        if supplier:
            rows += self._by_supplier.get(supplier, [])
        person = self._person_of.get(int(id_partener)) if id_partener else None
        if person:
            rows += self._by_person.get(person, [])
        return _unique(rows)

    def of_supplier(self, id_furnizor) -> list:
        return _unique(self._by_supplier.get(int(id_furnizor), [])) if id_furnizor else []


_SQL_OF_PARTNER = (
    f"SELECT {_COLUMNS} FROM Parteneri P JOIN {TABLE} C "
    "    ON C.IdPartener = P.IdPartener OR (P.IdFurnizor IS NOT NULL AND C.IdFurnizor = P.IdFurnizor) "
    "    OR (P.IdOm IS NOT NULL AND C.IdOm = P.IdOm) "
    " WHERE P.IdPartener = %s"
)


def accounts_of_partner(cursor, id_partener) -> list:
    cursor.execute(_SQL_OF_PARTNER, (id_partener,))
    return _unique(cursor.fetchall())


def accounts_of_supplier(cursor, id_furnizor) -> list:
    if not id_furnizor:
        return []
    cursor.execute(f"SELECT {_COLUMNS} FROM {TABLE} C WHERE C.IdFurnizor = %s", (id_furnizor,))
    return _unique(cursor.fetchall())


def accounts_of_cf(cursor, cod_fiscal) -> list:
    """The accounts of the supplier with this fiscal code (any way of writing it); none when no partner of the unit has the code."""
    return accounts_of_supplier(cursor, furnizori.id_in_unit(cursor, cod_fiscal))


def default_of_partner(cursor, id_partener) -> tuple:
    """(IBAN, bank) of the proposed account of a partner row, ('', '') when there is none to propose."""
    account = default_account(accounts_of_partner(cursor, id_partener))
    return (account["iban"], account["banca"]) if account else ("", "")


def default_account_sql(alias: str, column: str = "IBAN") -> str:
    """A scalar subquery: `column` (IBAN or Banca) of the proposed account of the partner row `alias`; NULL when none.
    The same rule as `default_account`."""
    if column not in ("IBAN", "Banca"):
        raise ValueError(column)

    def match(c: str) -> str:
        return (f"({c}.IdPartener = {alias}.IdPartener OR ({alias}.IdFurnizor IS NOT NULL AND {c}.IdFurnizor = {alias}.IdFurnizor) "
                f"OR ({alias}.IdOm IS NOT NULL AND {c}.IdOm = {alias}.IdOm))")

    return (f"(SELECT C.{column} FROM {TABLE} C WHERE {match('C')} AND (C.Implicit <> 0 OR "
            f"(SELECT COUNT(DISTINCT C2.IBAN) FROM {TABLE} C2 WHERE {match('C2')}) = 1) "
            "ORDER BY C.Implicit DESC, C.IBAN LIMIT 1)")


# ---------------------------------------------------------------------------------------------
# writing
# ---------------------------------------------------------------------------------------------
def _owned(cursor, owner: Owner) -> list:
    condition, values = owner.where("C")
    cursor.execute(f"SELECT {_COLUMNS} FROM {TABLE} C WHERE {condition} ORDER BY C.IdCont", values)
    return [_account(r) for r in cursor.fetchall()]


def _insert(cursor, owner: Owner, iban: str, banca, implicit: bool) -> int:
    cursor.execute(f"INSERT INTO {TABLE} (IdFurnizor, IdOm, IdPartener, IBAN, Banca, Implicit) VALUES (%s, %s, %s, %s, %s, %s)",
                   (owner.id_furnizor, owner.id_om, owner.id_partener, iban, banca or None, 1 if implicit else 0))
    return int(cursor.lastrowid)


def _only_implicit(cursor, owner: Owner, id_cont: int) -> None:
    condition, values = owner.where()
    cursor.execute(f"UPDATE {TABLE} SET Implicit = (IdCont = %s) WHERE {condition}", (id_cont, *values))


def _use_of(cursor, id_cont: int):
    """The angajament-indicator that uses this account (its text), or None."""
    cursor.execute("SELECT L.CodAng, I.CodInd FROM Parteneri_Angajamente_Indicatori I "
                   "JOIN Parteneri_Angajamente L ON L.IdLegAng = I.IdLegAng WHERE I.IdCont = %s "
                   "ORDER BY L.CodAng, I.CodInd LIMIT 1", (id_cont,))
    rows = cursor.fetchall()
    if not rows:
        return None
    return "-".join(p for p in (_text(rows[0]["CodAng"]), _text(rows[0]["CodInd"])) if p)


def ensure_account(cursor, owner: Owner, iban: str, banca, bic: dict) -> int:
    """The owner's account with this IBAN (already compact and valid), added when missing. An existing account and the
    «implicit» marks are left as they are; the first account of an owner is marked."""
    owned = _owned(cursor, owner)
    for account in owned:
        if account["iban"] == iban:
            return account["id_cont"]
    return _insert(cursor, owner, iban, _text(banca) or bank_from_iban(iban, bic), not owned)


def _merge_row_into(cursor, id_partener: int, column: str, id_owner: int, label: str) -> list:
    """
    The accounts written on a partner row go to its new owner (`column` = IdFurnizor or IdOm). An IBAN the owner already has stays
    once: the double row is deleted and the indicators that used it move to the one that stays. A moved account gives up its
    «implicit» mark when the owner has one already. Returns a line of text for each account moved or merged.
    """
    if column not in ("IdFurnizor", "IdOm"):
        raise ValueError(column)
    lines = []
    for account in _owned(cursor, Owner(id_partener=id_partener)):
        cursor.execute(f"SELECT IdCont FROM {TABLE} WHERE {column} = %s AND IBAN = %s", (id_owner, account["iban"]))
        kept = cursor.fetchall()
        if kept:
            cursor.execute("UPDATE Parteneri_Angajamente_Indicatori SET IdCont = %s WHERE IdCont = %s",
                           (int(kept[0]["IdCont"]), account["id_cont"]))
            cursor.execute(f"DELETE FROM {TABLE} WHERE IdCont = %s", (account["id_cont"],))
            lines.append(f"{account['iban']} exista deja la {label}")
            continue
        cursor.execute(f"SELECT 1 FROM {TABLE} WHERE {column} = %s AND Implicit <> 0 LIMIT 1", (id_owner,))
        marked = bool(cursor.fetchall())
        cursor.execute(f"UPDATE {TABLE} SET {column} = %s, IdPartener = NULL, Implicit = %s WHERE IdCont = %s",
                       (id_owner, 0 if marked else (1 if account["implicit"] else 0), account["id_cont"]))
        lines.append(f"{account['iban']} a trecut la {label}")
    return lines


def merge_into_supplier(cursor, id_partener: int, id_furnizor: int) -> list:
    """A partner row received its supplier: the accounts written on the row go to the supplier (see `_merge_row_into`)."""
    return _merge_row_into(cursor, id_partener, "IdFurnizor", id_furnizor, "furnizor")


def merge_into_person(cursor, id_partener: int, id_om: int) -> list:
    """Slice AV20-01: a partner row received its person: the accounts written on the row go to the person."""
    return _merge_row_into(cursor, id_partener, "IdOm", id_om, "persoana")


def attach_supplier(cursor, id_partener: int, id_furnizor) -> list:
    """Sets the supplier of a partner row (None = none) and, when it has one, hands the row's own accounts to it."""
    cursor.execute("UPDATE Parteneri SET IdFurnizor = %s WHERE IdPartener = %s", (id_furnizor, id_partener))
    return merge_into_supplier(cursor, id_partener, id_furnizor) if id_furnizor else []


def _valid(cursor, iban: str, where: str) -> None:
    """The shape always; the check digits only of a value the table does not hold yet (one the operator brings now)."""
    ok = is_iban(iban)
    if ok:
        cursor.execute(f"SELECT 1 FROM {TABLE} WHERE IBAN = %s LIMIT 1", (iban,))
        ok = bool(cursor.fetchall()) or check_digits_ok(iban)
    if not ok:
        raise PartnerRefused(f"{where}: «{iban}» nu este un IBAN valid (2 litere, 2 cifre de control și restul contului).")


def save_accounts(cursor, owner: Owner, rows, bic: dict) -> set:
    """
    Writes the accounts the window shows: [{id_cont | None, iban, banca, implicit}]. A saved account is changed on its
    own key; a new one is added; nothing is deleted here (see `delete_accounts`). A new or changed IBAN is checked,
    one left as it was is not. Returns the keys of the rows written.
    """
    if not isinstance(rows, list):
        raise PartnerRefused("Lista conturilor nu are forma așteptată.")
    existing = {a["id_cont"]: a for a in _owned(cursor, owner)}
    by_iban = {a["iban"]: a for a in existing.values()}
    prepared, seen_iban, seen_id, marked = [], set(), set(), 0
    for position, row in enumerate(rows, start=1):
        where = f"Conturile, rândul {position}"
        if not isinstance(row, dict):
            raise PartnerRefused(f"{where} nu are forma așteptată.")
        iban = compact(row.get("iban"))
        if not iban:
            raise PartnerRefused(f"{where}: completați contul sau scoateți rândul.")
        if iban in seen_iban:
            raise PartnerRefused(f"{where}: contul {iban} apare de două ori.")
        seen_iban.add(iban)
        banca = _text(row.get("banca"))
        if len(banca) > 255:
            raise PartnerRefused(f"{where}: «Banca» are peste 255 de caractere.")
        try:
            id_cont = int(row.get("id_cont") or 0)
        except (TypeError, ValueError):
            raise PartnerRefused(f"{where} nu are forma așteptată.") from None
        # A key of another owner counts as a new row, matched by its IBAN.
        account = existing.get(id_cont) or by_iban.get(iban)
        if account is not None:
            if account["id_cont"] in seen_id:
                raise PartnerRefused(f"{where}: contul {iban} apare de două ori.")
            seen_id.add(account["id_cont"])
        _valid(cursor, iban, where)
        implicit = bool(row.get("implicit"))
        marked += 1 if implicit else 0
        prepared.append((account, iban, banca or bank_from_iban(iban, bic), implicit))
    if marked > 1:
        raise PartnerRefused("Un singur cont poate fi «implicit».")
    for account, iban, _banca, _implicit in prepared:
        other = by_iban.get(iban)
        if account is not None and other is not None and other["id_cont"] != account["id_cont"] \
                and other["id_cont"] not in seen_id:
            raise PartnerRefused(f"Contul {iban} există deja la acest partener. Salvați întâi scoaterea lui.")

    # Two rows may swap their accounts: every changed one is first parked under a text of its own.
    for account, iban, _banca, _implicit in prepared:
        if account is not None and account["iban"] != iban:
            cursor.execute(f"UPDATE {TABLE} SET IBAN = %s WHERE IdCont = %s",
                           ("~%d" % account["id_cont"], account["id_cont"]))
    kept, chosen = set(), None
    for account, iban, banca, implicit in prepared:
        if account is None:
            id_cont = _insert(cursor, owner, iban, banca, implicit)
        else:
            id_cont = account["id_cont"]
            cursor.execute(f"UPDATE {TABLE} SET IBAN = %s, Banca = %s, Implicit = %s WHERE IdCont = %s",
                           (iban, banca or None, 1 if implicit else 0, id_cont))
        kept.add(id_cont)
        if implicit:
            chosen = id_cont
    if chosen is not None:
        _only_implicit(cursor, owner, chosen)
    return kept


def account_for_row(cursor, owner: Owner, row: dict, where: str, bic: dict):
    """
    The key of the account an angajament code row names: `cont_bancar` (the account as text) with, when the window knows
    it, `id_cont`. Empty text = no account. A text the owner does not have yet is added to its accounts.
    """
    iban = compact(row.get("cont_bancar"))
    if not iban:
        return None
    if str(row.get("id_cont") or "").isdigit():
        wanted = int(row["id_cont"])
        for account in _owned(cursor, owner):
            if account["id_cont"] == wanted and account["iban"] == iban:
                return wanted
    _valid(cursor, iban, where)
    return ensure_account(cursor, owner, iban, None, bic)


def delete_accounts(cursor, owner: Owner, ids, kept: set) -> None:
    """Removes the accounts the operator took out. One that an indicator still uses is refused, naming it."""
    if ids is None:
        return
    if not isinstance(ids, list):
        raise PartnerRefused("Lista conturilor scoase nu are forma așteptată.")
    owned = {a["id_cont"]: a for a in _owned(cursor, owner)}
    for raw in ids:
        try:
            id_cont = int(raw)
        except (TypeError, ValueError):
            raise PartnerRefused("Lista conturilor scoase nu are forma așteptată.") from None
        if id_cont in kept or id_cont not in owned:
            continue
        use = _use_of(cursor, id_cont)
        if use is not None:
            raise PartnerRefused(f"Contul {owned[id_cont]['iban']} este legat de codul de angajament {use}; "
                                 "alegeți acolo alt cont, apoi scoateți-l.")
        cursor.execute(f"DELETE FROM {TABLE} WHERE IdCont = %s", (id_cont,))


def set_single_account(cursor, owner: Owner, iban, banca, bic: dict) -> None:
    """
    A K-BOT version from before the accounts list sends ONE account (`cont_iban` / `banca`): the one it was shown as
    proposed. Unchanged -> nothing but its bank; another one -> that account becomes the proposed one (an existing one is
    marked; else the proposed one is changed on its own key, unless an indicator uses it, in which case a new one is
    added); emptied -> the proposed one is removed (refused while an indicator uses it).
    """
    owned = _owned(cursor, owner)
    current = default_account(owned)
    value = compact(iban)
    bank = _text(banca)
    if not value:
        if current is not None:
            delete_accounts(cursor, owner, [current["id_cont"]], set())
        return
    found = next((a for a in owned if a["iban"] == value), None)
    _valid(cursor, value, "Cont IBAN")
    if found is not None:
        id_cont = found["id_cont"]
        if bank and bank != found["banca"]:
            cursor.execute(f"UPDATE {TABLE} SET Banca = %s WHERE IdCont = %s", (bank, id_cont))
    elif current is not None and _use_of(cursor, current["id_cont"]) is None:
        id_cont = current["id_cont"]
        cursor.execute(f"UPDATE {TABLE} SET IBAN = %s, Banca = %s WHERE IdCont = %s",
                       (value, bank or bank_from_iban(value, bic) or None, id_cont))
    else:
        id_cont = _insert(cursor, owner, value, bank or bank_from_iban(value, bic), False)
    _only_implicit(cursor, owner, id_cont)
