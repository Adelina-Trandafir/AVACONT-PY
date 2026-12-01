# routes/avacont/introducere_date/operatii/NoteC_partener.py
"""
SLICE-AV19-01: what a payment takes from the partner -- the angajament codes of the classification and the bank account.

CODES. The links of the partner's supplier (Parteneri_Angajamente / _Indicatori, by IdFurnizor since slice AV19-05) whose indicator has the
classification of the operation (FX_Indicatori.IdClsf). Several matches: the operator chooses (`id_leg_ind`). A partner without a
supplier (internal, scholarship beneficiary, a code ANAF does not know) has none. Parteneri_Coduri is not read any more.

ACCOUNT, in this order: the one the operator chose (`id_cont`); the one of the angajament code in force; the partner's
proposed one (marked «implicit», else its only one); none -- the operator chooses.
"""
from utils import partner_accounts

from .NoteC_tranzactie import NoteCEroare

_SQL_CODES = (
    "SELECT I.IdLegInd, F.IdClsf, L.CodAng, I.CodInd, C.IBAN "
    "  FROM Parteneri_Angajamente L "
    "  JOIN Parteneri_Angajamente_Indicatori I ON I.IdLegAng = L.IdLegAng "
    "  JOIN FX_Indicatori F ON F.CodAI = I.CodAI "
    "  LEFT JOIN Parteneri_Conturi C ON C.IdCont = I.IdCont "
    " WHERE L.IdFurnizor = %s "
    " ORDER BY L.CodAng, I.CodInd, I.IdLegInd"
)


def _partener(cursor, id_partener):
    if id_partener is None:
        return None
    cursor.execute("SELECT IdPartener, Tip, CodFiscal, IdFurnizor FROM Parteneri WHERE IdPartener = %s", (id_partener,))
    rows = cursor.fetchall()
    return rows[0] if rows else None


def _codes(cursor, partener):
    """The links of the partner's supplier; none when the partner has no supplier."""
    if partener is None or partener["IdFurnizor"] is None:
        return []
    cursor.execute(_SQL_CODES, (partener["IdFurnizor"],))
    return cursor.fetchall()


def clasificatii_ale_partenerului(cursor, id_partener) -> set:
    """The classifications (IDClsf) the partner has angajament codes on."""
    return {r["IdClsf"] for r in _codes(cursor, _partener(cursor, id_partener)) if r["IdClsf"]}


def cont_si_coduri(cursor, id_partener, id_clsf, id_leg_ind=None, id_cont=None) -> dict:
    """
    {Codurile: [{IdLegInd, CodAng, CodInd, ContBancar}], Coduri: the one in force | None,
     Conturi: [{IdCont, IBAN, Banca, Implicit}], IdCont: the account in force when it is one of the partner's,
     ContIBAN: the account in force | ''}. A chosen code or account that is not the partner's is refused.
    """
    partener = _partener(cursor, id_partener)
    codurile = []
    if partener is not None and id_clsf:
        codurile = [{"IdLegInd": r["IdLegInd"], "CodAng": r["CodAng"] or "", "CodInd": r["CodInd"] or "",
                     "ContBancar": r["IBAN"] or ""}
                    for r in _codes(cursor, partener) if r["IdClsf"] == id_clsf]
    if id_leg_ind is not None:
        coduri = next((c for c in codurile if c["IdLegInd"] == id_leg_ind), None)
        if coduri is None:
            raise NoteCEroare("Codul de angajament ales nu este al partenerului pe această clasificație.", "COD_STRAIN")
    else:
        coduri = codurile[0] if len(codurile) == 1 else None

    conturi = partner_accounts.accounts_of_partner(cursor, id_partener) if partener is not None else []
    if id_cont is not None:
        cont = next((a for a in conturi if a["id_cont"] == id_cont), None)
        if cont is None:
            raise NoteCEroare("Contul ales nu este al partenerului.", "CONT_PARTENER_STRAIN")
        iban = cont["iban"]
    elif coduri is not None and coduri["ContBancar"]:
        iban = coduri["ContBancar"]
    else:
        propus = partner_accounts.default_account(conturi)
        iban = propus["iban"] if propus else ""
    in_force = next((a["id_cont"] for a in conturi if a["iban"] == iban), None) if iban else None
    return {"Codurile": codurile, "Coduri": coduri, "IdCont": in_force, "ContIBAN": iban,
            "Conturi": [{"IdCont": a["id_cont"], "IBAN": a["iban"], "Banca": a["banca"], "Implicit": a["implicit"]}
                        for a in conturi]}


def motiv_fara_cont(info: dict) -> str:
    """Why no account could be taken (Romanian, the operator reads it)."""
    if info["Conturi"]:
        return ("Nu se poate adăuga operația de plată: partenerul are mai multe conturi și niciunul «implicit»; "
                "alegeți contul.")
    return "Nu se poate adăuga operația de plată: partenerul selectat nu are niciun cont bancar configurat!"


def motiv_fara_cod(info: dict) -> str:
    """Why the angajament code has to be chosen, or '' when there is nothing to choose."""
    if info["Coduri"] is None and len(info["Codurile"]) > 1:
        return "Partenerul are mai multe coduri de angajament pe această clasificație; alegeți unul."
    return ""
