# routes/avacont/introducere_date/salarii/stat_model.py
"""
The pay roll in memory (slice AV03-03): what the load builds, the calculation changes and the save writes. No Flask and no database here.

One ARTICLE = one article of the salary template: its ANG row and its VA / PC / PN rows. A row is named by the TEMPLATE it comes from, so the name is the
same before and after the first save: "A<IDS>" for the ANG row, "L<IDL>" for a line (a pay roll holds an article once and a template line once).
"""
import hashlib
from dataclasses import dataclass, field
from decimal import Decimal

ANG, VA, PC, PN = "ANG", "VA", "PC", "PN"
FEL_DIN_TIP = {"RETINERE": VA, "VIRAMENT": PC, "NUMERAR": PN}
TIP_DIN_FEL = {fel: tip for tip, fel in FEL_DIN_TIP.items()}
ORDINE_FEL = {VA: 1, PC: 2, PN: 3}

ZERO = Decimal(0)


class StatEroare(Exception):
    """A refusal the operator can act on: `reason` is a code, the text is Romanian."""

    def __init__(self, message, reason="STAT", status=409):
        super().__init__(message)
        self.reason = reason
        self.status = status

    def corp(self):
        return {"error": str(self), "reason": self.reason, "code": self.reason}


def nz(valoare):
    """An empty amount counts as zero (Access Nz)."""
    return ZERO if valoare is None else valoare


def bani(valoare):
    """1 234,50 for the operator; an empty amount is «gol»."""
    if valoare is None:
        return "gol"
    return "{:,.2f}".format(valoare).replace(",", " ").replace(".", ",")


@dataclass
class Rand:
    """One row of the pay roll. cont_* = TZ_PlanCont.IdCont (None = not found, see `eroare`), baza_* = the base account, part_* = Parteneri.IdPartener."""
    cheie: str
    fel: str
    ids: int
    idl: int | None
    explicatie: str
    cont_debit: int | None
    cont_credit: int | None
    baza_debit: int
    baza_credit: int
    part_debit: int | None
    part_credit: int | None
    simbol_debit: str
    simbol_credit: str
    este_cm: bool = False
    ordine: int = 0
    idl_va: int | None = None          # PC only: the template line of the VA it pays
    suma: Decimal | None = None
    id_salarii: int | None = None      # TZ_Salarii_Stat.IdSalarii of a saved ANG row
    id_linie: int | None = None        # TZ_Salarii_Stat_Linii.IdSalariiLinie of a saved line
    id_va_salvat: int | None = None    # TZ_Salarii_Stat_Linii.IDLVA as saved
    operatii: list = field(default_factory=list)   # [(IdOper, sum of the debit)]
    eroare: str | None = None

    @property
    def salvat(self):
        return self.id_salarii is not None if self.fel == ANG else self.id_linie is not None


@dataclass
class Articol:
    ids: int
    id_clsf: int | None
    clasificatie: str
    explicatie: str
    ang: Rand
    linii: list = field(default_factory=list)
    eroare: str | None = None          # nothing of the article can be changed while this is set

    def randuri(self):
        return [self.ang] + self.linii

    def de_felul(self, fel):
        return [r for r in self.linii if r.fel == fel]

    def nume(self, rand):
        """How the operator is told which row it is."""
        return "%s «%s» (%s)" % (rand.fel, rand.explicatie, self.clasificatie)


@dataclass
class Antet:
    id_stat: int | None
    id_subunitate: int
    clsff: str
    an: int
    luna: int
    explicatie: str
    zecimale: int


@dataclass
class Stat:
    antet: Antet
    sursa_sector: str
    capitol: str
    articole: list = field(default_factory=list)
    lasate_afara: list = field(default_factory=list)   # [(clasificatie, explicatie, motiv)]
    parteneri: dict = field(default_factory=dict)      # IdPartener -> (code, name)
    conturi: dict = field(default_factory=dict)        # IdCont -> name of the account (shown only; not part of the fingerprint)

    def randuri_dupa_cheie(self):
        """{key: (article, row)} in the order of the window."""
        return {r.cheie: (a, r) for a in self.articole for r in a.randuri()}


def _numar(valoare):
    return "" if valoare is None else str(Decimal(valoare).quantize(Decimal("0.01")))


def versiune(stat):
    """A fingerprint of everything the window was shown: the saved header, every row with its accounts, partners, text, amount and operations. A save is
    refused when the fingerprint changed since the load (another user, the template, the chart of accounts, new operations). A new pay roll has no saved
    explanation and decimals yet: the operator may still change them after the load, so they are left out for it."""
    a = stat.antet
    salvat = (a.explicatie, a.zecimale) if a.id_stat is not None else ()
    bucati = [repr((a.id_stat, a.id_subunitate, a.clsff, a.an, a.luna) + salvat)]
    for art in stat.articole:
        bucati.append(repr((art.ids, art.id_clsf, art.eroare)))
        for r in art.randuri():
            bucati.append(repr((r.cheie, r.fel, r.explicatie, r.cont_debit, r.cont_credit, r.part_debit, r.part_credit, r.este_cm, r.idl_va,
                                _numar(r.suma), r.id_salarii, r.id_linie, [(i, _numar(s)) for i, s in r.operatii], r.eroare)))
    return hashlib.sha256("\n".join(bucati).encode("utf-8")).hexdigest()
