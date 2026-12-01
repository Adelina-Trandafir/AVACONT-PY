"""
partner_beneficiari.py -- the beneficiaries of a supplier's invoices (slice AV19-05, table Parteneri_Beneficiari; plan H28-H31).

The supplier that ISSUES the invoices (the emitter) and the suppliers that RECEIVE the payment (the beneficiaries): the case of a
garnishment, where the invoices of one firm are paid to other fiscal codes. The links are kept in the database of each unit, for every
subunit; each pair once. The operator fills them in «Parteneri», on the emitter; at the payment, when the emitter has beneficiaries, the
operator chooses -- nothing is chosen alone.

Every function takes a DICTIONARY cursor of the unit database and runs inside the caller's transaction.
"""
from utils import furnizori
from utils.partner_accounts import PartnerRefused

TABLE = "Parteneri_Beneficiari"


def of_supplier(cursor, id_furnizor) -> list:
    """The beneficiaries of an emitter: [{id_furnizor, cod_fiscal, denumire}], by name."""
    if not id_furnizor:
        return []
    cursor.execute(
        f"SELECT F.IdFurnizor, F.CodFiscal, F.Denumire FROM {TABLE} B JOIN {furnizori.TABLE} F ON F.IdFurnizor = B.IdFurnizorBeneficiar "
        " WHERE B.IdFurnizorEmitent = %s ORDER BY F.Denumire, F.IdFurnizor", (id_furnizor,))
    return [{"id_furnizor": int(r["IdFurnizor"]), "cod_fiscal": str(r["CodFiscal"] or "").strip(),
             "denumire": str(r["Denumire"] or "").strip()} for r in cursor.fetchall()]


def all_of_database(cursor) -> dict:
    """{emitter IdFurnizor: [beneficiary, ...]} of the whole unit database (the list of the window)."""
    cursor.execute(
        f"SELECT B.IdFurnizorEmitent, F.IdFurnizor, F.CodFiscal, F.Denumire FROM {TABLE} B "
        f"JOIN {furnizori.TABLE} F ON F.IdFurnizor = B.IdFurnizorBeneficiar ORDER BY F.Denumire, F.IdFurnizor")
    result = {}
    for r in cursor.fetchall():
        result.setdefault(int(r["IdFurnizorEmitent"]), []).append({
            "id_furnizor": int(r["IdFurnizor"]), "cod_fiscal": str(r["CodFiscal"] or "").strip(),
            "denumire": str(r["Denumire"] or "").strip()})
    return result


def save(cursor, id_furnizor, wanted) -> None:
    """
    Makes the beneficiaries of the emitter exactly `wanted` (a list of IdFurnizor): the missing ones are added, the others removed.
    The emitter is not its own beneficiary; every key must be a supplier of Furnizori.
    """
    if not isinstance(wanted, list):
        raise PartnerRefused("Lista beneficiarilor nu are forma așteptată.")
    if not id_furnizor:
        if wanted:
            raise PartnerRefused("Beneficiarii se leagă de un furnizor; partenerul nu are furnizor.")
        return
    ids = []
    for raw in wanted:
        try:
            value = int(raw)
        except (TypeError, ValueError):
            raise PartnerRefused("Lista beneficiarilor nu are forma așteptată.") from None
        if value == id_furnizor:
            raise PartnerRefused("Furnizorul nu poate fi propriul beneficiar.")
        if value not in ids:
            ids.append(value)
    for value in ids:
        if not furnizori.in_unit(cursor, value):
            raise PartnerRefused("Un beneficiar nu este între furnizorii unității. Reîncărcați partenerii.")
    cursor.execute(f"SELECT IdFurnizorBeneficiar FROM {TABLE} WHERE IdFurnizorEmitent = %s", (id_furnizor,))
    have = {int(r["IdFurnizorBeneficiar"]) for r in cursor.fetchall()}
    for value in ids:
        if value not in have:
            cursor.execute(f"INSERT INTO {TABLE} (IdFurnizorEmitent, IdFurnizorBeneficiar) VALUES (%s, %s)", (id_furnizor, value))
    for value in have - set(ids):
        cursor.execute(f"DELETE FROM {TABLE} WHERE IdFurnizorEmitent = %s AND IdFurnizorBeneficiar = %s", (id_furnizor, value))
