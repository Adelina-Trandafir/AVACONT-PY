# routes/forexe/finantare_valori.py
"""
Slice AV25-08: the quarters finantare.org gives for a row of Clasificatii_Buget / Clasificatii_Rectificari, read from the saved
history (ORG_Buget, ORG_BugetCheltuiala). Nothing is stored for this: it is worked out each time.

A place is (IdClsf, None) for the initial budget and (IdClsf, DOCUMENT) for a rectification (the document is the «Motiv» of the
site). The influence of a line is worked out as the window of finantare.org does it (FinantareComparator): a file of influences
says it itself, else it is the version minus the version before it. A place with two different answers is left out: nothing is
chosen for the operator.
"""
from decimal import Decimal

_COLOANE = ("Trim1", "Trim2", "Trim3", "Trim4")
_ZERO = (Decimal("0.00"),) * 4

_SQL_ARE_ISTORIC = (
    "SELECT COUNT(*) AS N FROM information_schema.COLUMNS "
    " WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'ORG_BugetCheltuiala' AND COLUMN_NAME = 'Trim1'"
)
_SQL_LINII = (
    "SELECT L.IdClsf, B.Tip, B.TipBug, B.Motiv, L.Trim1, L.Trim2, L.Trim3, L.Trim4 "
    "  FROM ORG_BugetCheltuiala L JOIN ORG_Buget B ON B.IdOrgBuget = L.IdOrgBuget "
    " WHERE B.DataVersiune IS NOT NULL AND B.An = %s {filtru} "
    " ORDER BY B.DataVersiune, B.IdBugetFinantare"
)


def cantitati(valori) -> tuple:
    """Four quarters as money, comparable: an empty quarter is zero."""
    return tuple(Decimal(str(v if v is not None else 0)).quantize(Decimal("0.01")) for v in valori)


def normalizeaza_document(text) -> str:
    """Runs of spaces collapsed, edges trimmed, upper case (FinantareComparator.NormalizeDocument)."""
    return " ".join(str(text or "").split()).upper()


def valori_finantare(cursor, an: int, id_clsf: int = None) -> dict:
    """{(id_clsf, document or None): (trim1, trim2, trim3, trim4)} for one year; id_clsf None = every classification.
    `cursor` is a dictionary cursor. A database without the history answers {}."""
    cursor.execute(_SQL_ARE_ISTORIC)
    if not cursor.fetchall()[0]["N"]:
        return {}
    if id_clsf is None:
        cursor.execute(_SQL_LINII.format(filtru=""), (an,))
    else:
        cursor.execute(_SQL_LINII.format(filtru="AND L.IdClsf = %s"), (an, id_clsf))

    inainte = {}
    gasite = {}
    for r in cursor.fetchall():
        clsf = int(r["IdClsf"])
        valori = cantitati(r[c] for c in _COLOANE)
        initial = str(r["Tip"] or "").strip().lower() == "initial"
        fel = str(r["TipBug"] or "").strip()
        vechi = inainte.get(clsf, _ZERO)
        if fel == "influente" or (not fel and not initial and valori == _ZERO):
            influenta = valori
            inainte[clsf] = tuple(a + b for a, b in zip(vechi, valori))
        else:
            influenta = tuple(b - a for a, b in zip(vechi, valori))
            inainte[clsf] = valori
        if influenta == _ZERO:
            continue  # a line with no influence is never written into Clasificatii
        loc = (clsf, None if initial else normalizeaza_document(r["Motiv"]))
        gasite.setdefault(loc, set()).add(valori if initial else influenta)
    return {loc: next(iter(v)) for loc, v in gasite.items() if len(v) == 1}
