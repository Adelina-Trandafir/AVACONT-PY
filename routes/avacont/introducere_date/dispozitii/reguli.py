# routes/avacont/introducere_date/dispozitii/reguli.py
"""
What the budget credit orders share (slice DISP-04): the error, the reading of a request, the subunits and their classifications, the text of a title.

The classifications a subunit works on (plan PLAN_AV_DISPOZITII_BUGETARE.md, difference 15: subunit + sector-source + chapter + title):
a child subunit reads its parent's; else a subunit reads its own; a project subunit, or one made in K-BOT (no Access unit), reads the ones of the units of
the same sector+source that are neither a project nor a child. The sector+source («CCB», account of budget credits) is the one of the subunit.
"""
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

CENT = Decimal("0.01")
_LIMITA = Decimal("10000000000000000")      # decimal(18,2)

# Access never offers title 85 (Disp2020, Cap_LostFocus).
TITLU_EXCLUS = "85"


class DispEroare(Exception):
    """A refusal the operator can act on; the text is Romanian."""

    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def intreg(valoare, nume, obligatoriu=True):
    if valoare is None or valoare == "":
        if obligatoriu:
            raise DispEroare("Câmpul «%s» lipsește." % nume)
        return None
    if type(valoare) is not int and not (isinstance(valoare, str) and valoare.isascii() and valoare.isdigit()):
        raise DispEroare("Câmpul «%s» nu este valid." % nume)
    numar = int(valoare)
    if not 0 < numar <= 2147483647:
        raise DispEroare("Câmpul «%s» nu este valid." % nume)
    return numar


def zi(valoare):
    try:
        return datetime.strptime(str(valoare)[:10], "%Y-%m-%d").date()
    except (TypeError, ValueError) as err:
        raise DispEroare("Data dispoziției nu este o dată validă.") from err


def suma(valoare, unde):
    """The amount as sent: never rounded (more than two decimals is refused). Empty = 0, a row the operator did not fill."""
    if valoare is None or valoare == "":
        return Decimal("0.00")
    try:
        numar = Decimal(str(valoare))
        if not numar.is_finite() or abs(numar) >= _LIMITA or numar != numar.quantize(CENT):
            raise InvalidOperation
    except (InvalidOperation, ValueError) as err:
        raise DispEroare("%s: suma nu este validă (cel mult două zecimale)." % unde) from err
    return numar.quantize(CENT)


def text_scurt(valoare, nume):
    text = str(valoare or "").strip()
    if len(text) > 255:
        raise DispEroare("«%s» are cel mult 255 de caractere." % nume)
    return text


def iso(valoare):
    if isinstance(valoare, (date, datetime)):
        return valoare.strftime("%Y-%m-%d")
    return None if valoare is None else str(valoare)[:10]


def data_ro(valoare):
    return valoare.strftime("%d.%m.%Y") if valoare is not None else "fără dată"


def lei(valoare):
    """1234567.5 -> «1.234.567,50»."""
    return f"{valoare:,.2f}".replace(",", " ").replace(".", ",").replace(" ", ".")


def explicatie_implicita(suma_titlu, denumire):
    """The text Access writes on a title (difference 13: the name comes from DefaTitlu)."""
    prefix = "RETRAGERE CR. " if suma_titlu < 0 else "DESCHIDERE CR. "
    return (prefix + (denumire or "").strip())[:255].strip()


def explicatie_titlu(scrisa, suma_titlu, denumire):
    """
    Difference 14: what the operator wrote stays. Only an empty text, or the default one (of either sign), is (re)written.
    """
    implicite = (explicatie_implicita(Decimal(1), denumire), explicatie_implicita(Decimal(-1), denumire))
    if not scrisa or scrisa in implicite:
        return explicatie_implicita(suma_titlu, denumire)
    return scrisa


# ── the subunits and their classifications ──────────────────────────────────

def subunitati(cursor) -> dict:
    """{IdSubunitate: row} of every subunit. `cursor` is a dictionary cursor."""
    cursor.execute("SELECT IdSubunitate, Denumire, SursaSector, IdUnitateAccess, IdSubunitateParinte, Proiect, Activ FROM TZ_Subunitati")
    return {int(r["IdSubunitate"]): r for r in cursor.fetchall()}


def subunitate(subs: dict, id_subunitate: int):
    rand = subs.get(id_subunitate)
    if rand is None or not rand["Activ"]:
        raise DispEroare("Subunitatea aleasă nu există sau nu este activă.", 404)
    return rand


def unitati_clasificatii(subs: dict, sub) -> list:
    """The IdUnitate numbers whose classifications the subunit works on (see the top of the file)."""
    parinte = subs.get(sub["IdSubunitateParinte"]) if sub["IdSubunitateParinte"] else None
    if parinte is not None and parinte["IdUnitateAccess"] is not None:
        return [int(parinte["IdUnitateAccess"])]
    if sub["IdUnitateAccess"] is not None and not sub["Proiect"]:
        return [int(sub["IdUnitateAccess"])]
    return [int(s["IdUnitateAccess"]) for s in subs.values()
            if s["IdUnitateAccess"] is not None and not s["Proiect"] and not s["IdSubunitateParinte"] and s["SursaSector"] == sub["SursaSector"]]


def clasificatii(cursor, unitati: list, ccb: str) -> dict:
    """{IDClsf: row} of the classifications of those units on that sector+source, without title 85."""
    if not unitati:
        return {}
    semne = ", ".join(["%s"] * len(unitati))
    cursor.execute("SELECT IDClsf, Clsf, Capitol, Titlu, Denumire FROM Clasificatii WHERE IdUnitate IN (" + semne + ") AND SS = %s AND Titlu <> %s "
                   "ORDER BY Clsf, IDClsf", tuple(unitati) + (ccb, TITLU_EXCLUS))
    return {int(r["IDClsf"]): r for r in cursor.fetchall()}


def nume_titluri(cursor) -> dict:
    """{Titlu: Denumire} of the common nomenclator."""
    cursor.execute("SELECT Titlu, Denumire FROM AVACONT_COMUN.DefaTitlu ORDER BY Titlu")
    return {str(r["Titlu"]): (r["Denumire"] or "").strip() for r in cursor.fetchall()}
