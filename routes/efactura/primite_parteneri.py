# routes/efactura/primite_parteneri.py
"""
The partner of a received e-invoice's supplier, found by TAX CODE ONLY (slice 00EF-55). Shared by the sending to VERCON (primite_vercon.py) and the «Contari»
(NoteC_contari*, SLICE-AV08-04). Nothing else decides: not the name, not «Ascuns» (a hidden partner is found too), not the unit. The normalisation is the one rule of
utils.vercon_suppliers.

The partner in force for a supplier is, in this order: the one the operator named in the request; the only one with the code. Several: None, and the operator
chooses, EVERY time (slice AV19-05, H9: no accounting code is remembered for a supplier any more, EF_FurnizorPartener is gone). A supplier that has no partner row in
the unit is not created here: the operator is sent to «Parteneri», where the code is given (H16). When an operation is done for an invoice, the partner it used stops
being hidden (`activeaza`), in the same transaction.
"""
from utils import partner_accounts
from utils import vercon_efactura as associations

from .tokens import EfEroare


def parteneri(cursor, cui):
    """EVERY partner row whose tax code equals this CUI, visible rows first: [{IdPartener, CodPartener, Denumire, Adresa, ContIBAN, Banca, Ascuns}].
    ContIBAN / Banca are the partner's proposed account (slice AV19-01: marked «implicit», else the only one, else empty)."""
    code = associations.fiscal_code(cui)
    if not code:
        return []
    cursor.execute("SELECT p.IdPartener, p.CodPartener, p.DenumirePartener, p.Adresa, COALESCE(p.Ascuns, 0) AS Ascuns FROM Parteneri p WHERE "
                   + associations.fiscal_sql("p.CodFiscal") + " = %s ORDER BY (COALESCE(p.Ascuns, 0) <> 0), p.DenumirePartener, p.IdPartener", (code,))
    result = []
    for r in cursor.fetchall():
        iban, banca = partner_accounts.default_of_partner(cursor, r["IdPartener"])
        result.append({"IdPartener": r["IdPartener"], "CodPartener": r["CodPartener"], "Denumire": r["DenumirePartener"] or "", "Adresa": r["Adresa"] or "",
                       "ContIBAN": iban, "Banca": banca, "Ascuns": bool(r["Ascuns"])})
    return result


def alege(candidati, id_partener):
    """The partner row to work with, or None while the operator still has to choose. Order: `id_partener` (refused when it is not among the candidates), then
    the only candidate."""
    if id_partener is not None and (isinstance(id_partener, bool) or not isinstance(id_partener, int)):
        raise EfEroare("«id_partener» trebuie să fie un număr.", "CAMP_INVALID", 400)
    if not candidati:
        return None
    if id_partener is not None:
        chosen = next((p for p in candidati if p["IdPartener"] == id_partener), None)
        if chosen is None:
            raise EfEroare("Partenerul ales nu are codul fiscal al furnizorului.", "PARTENER_INVALID", 409)
        return chosen
    return candidati[0] if len(candidati) == 1 else None


def rezolva(cursor, cui, id_partener=None):
    """(candidates, partner in force | None) for the supplier with this CUI."""
    candidati = parteneri(cursor, cui)
    return candidati, alege(candidati, id_partener)


def activeaza(cursor, id_partener):
    """The partner an invoice was processed for enters the flow: it stops being hidden."""
    cursor.execute("UPDATE Parteneri SET Ascuns = 0 WHERE IdPartener = %s AND COALESCE(Ascuns, 0) <> 0", (id_partener,))

