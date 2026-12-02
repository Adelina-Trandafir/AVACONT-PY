"""
persoane.py -- the natural persons of a unit database (slice AV20-01, table Persoane).
Plan: docs/PLANS/PLAN_AV_BURSE.md (§5.3, P1-P10). Structure: sql/AV20_01_01_persoane.sql (the same rules, for the rows already there).

A partner of ANY Tip whose CodFiscal is a valid CNP points at its person (Parteneri.IdOm). IdOm is the key of Persoane and the CNP is
unique there; the doubles brought from Access (the same CNP on several codes) all point at the same person. Tip stays on the partner:
IdOm says the partner is a person, Tip says what kind of partner the code is. The accounts of the person are in Parteneri_Conturi
(IdOm, utils/partner_accounts.py). A partner without a valid CNP has no person; nothing is invented.

Every function takes a DICTIONARY cursor of the unit database and runs inside the caller's transaction.
"""
from utils import partner_accounts as accounts

TABLE = "Persoane"
SQL_FILE = "sql/AV20_01_01_persoane.sql"

# Counties 80 and 81 are not a county: persons born abroad who later got a Romanian CNP (as routes/adechit/domain.py).
_FOREIGN_BORN_CODES = (80, 81)
_WEIGHTS = "279146358279"


def cnp_of(value) -> str:
    """
    The CNP of a fiscal code (spaces dropped) when it is a valid one, else ''. The rule of vercnp as ported in
    routes/adechit/domain.py (month up to 12, day up to 31, county up to 52 or 80 / 81, the control digit), plus a first digit
    other than 0. The SQL file applies the same rule.
    """
    code = "".join(str(value or "").split())
    if len(code) != 13 or not code.isascii() or not code.isdigit() or code[0] == "0":
        return ""
    if int(code[3:5]) > 12 or int(code[5:7]) > 31:
        return ""
    county = int(code[7:9])
    if county > 52 and county not in _FOREIGN_BORN_CODES:
        return ""
    check = sum(int(digit) * int(weight) for digit, weight in zip(code[:12], _WEIGHTS)) % 11
    if check == 10:
        check = 1
    return code if int(code[12]) == check else ""


def ensure(cursor, cnp: str, nume, adresa) -> int:
    """
    The person of this (valid) CNP, added when missing. The name and the address are the ones just saved on a partner of that CNP:
    the person is one, so the last save in «Parteneri» names it. Two users saving the same CNP at once get the same row.
    """
    cursor.execute(
        f"INSERT INTO {TABLE} (CNP, Nume, Adresa) VALUES (%s, %s, %s) "
        "ON DUPLICATE KEY UPDATE Nume = VALUES(Nume), Adresa = VALUES(Adresa), IdOm = LAST_INSERT_ID(IdOm)",
        (cnp, str(nume or "").strip()[:255], (str(adresa or "").strip()[:255]) or None))
    return int(cursor.lastrowid)


def link_partner(cursor, id_partener: int, cod_fiscal, nume, adresa):
    """
    Points the partner row at the person of its CNP (None when the code is not a valid CNP, or the name is empty) and hands the
    accounts written on the row to the person. Returns the IdOm, or None.
    """
    cnp = cnp_of(cod_fiscal)
    id_om = ensure(cursor, cnp, nume, adresa) if cnp and str(nume or "").strip() else None
    cursor.execute("UPDATE Parteneri SET IdOm = %s WHERE IdPartener = %s", (id_om, id_partener))
    if id_om:
        accounts.merge_into_person(cursor, id_partener, id_om)
    return id_om
