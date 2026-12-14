"""
Rules of the monthly scholarship statement (slice BRS0-02). No Flask and no database here.

Sources: methodology HG 732/2025 as amended by HG 738/2026 (art. 5, 6, 15, 18, 19, 21) and the operator's decisions of 12.12.2026:
  * working days of a month (NZL) = Monday to Friday, without the legal holidays that fall on them;
  * vacation days (NZV) = those same working days that are inside a vacation, so a holiday is never counted twice;
  * every amount is rounded to whole lei, month by month.

A position that cannot be decided from confirmed data is BLOCKED (Suma = None) with the reason; nothing is assumed.
"""
from calendar import monthrange
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

from ..burse.burse_reguli import nume_normal  # noqa: F401  (the one way names are compared)

MERIT, SOCIAL, TEHNOLOGICA, MAME = "ME", "SO", "TE", "MM"
TIPURI = {MERIT: "merit", SOCIAL: "socială", TEHNOLOGICA: "tehnologică", MAME: "mame minore"}
METODA = 1   # the formulas of this file; an edition of the values says which method it is for
LUNI_VARA = (7, 8)   # art. 15 (2): the months entirely inside the summer vacation


class StatEroare(Exception):
    """A refusal the operator can act on."""

    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def an_scolar_al(an, luna):
    """The school year (the year it starts in) of a calendar month: September to August."""
    return an if luna >= 9 else an - 1


def luni_an_scolar(an_scolar):
    return [(an_scolar, m) for m in range(9, 13)] + [(an_scolar + 1, m) for m in range(1, 9)]


def capete_luna(an, luna):
    return date(an, luna, 1), date(an, luna, monthrange(an, luna)[1])


def zile_lucratoare(an, luna, sarbatori):
    """The working days of the month: Monday to Friday without the holidays."""
    first, last = capete_luna(an, luna)
    days = []
    day = first
    while day <= last:
        if day.weekday() < 5 and day not in sarbatori:
            days.append(day)
        day += timedelta(days=1)
    return days


def in_vacanta(day, vacante):
    return any(v["DeLa"] <= day <= v["PanaLa"] for v in vacante)


_ROMAN = {"I": 1, "II": 2, "III": 3, "IV": 4, "V": 5, "VI": 6, "VII": 7, "VIII": 8, "IX": 9, "X": 10, "XI": 11, "XII": 12, "XIII": 13}


def clasa_din_text(text):
    """«VI B» -> (6, "B"), «P A» -> (0, "A"), «VIII iv» -> (8, "iv"); None when the text is not such a class."""
    parts = str(text or "").split(None, 1)
    if not parts:
        return None
    head = parts[0].upper()
    nivel = 0 if head == "P" else _ROMAN.get(head)
    if nivel is None:
        return None
    litera = parts[1].strip() if len(parts) > 1 else ""
    return (nivel, litera) if len(litera) <= 20 else None


def lei(value):
    """Whole lei, as the unit pays (operator, 12.12.2026)."""
    return value.quantize(Decimal("1"), rounding=ROUND_HALF_UP).quantize(Decimal("0.01"))


def cuantum_pentru(drept, editie):
    """The amount of a right: its own for a supplement, else the national one of the edition; None when there is none."""
    if drept.get("SumaSupliment") is not None:
        return drept["SumaSupliment"]
    return editie["valori"].get("CUANTUM_" + drept["Tip"]) if editie else None


def _rezultat(nzl, nzv, suma, motiv=None):
    return {"nzl": nzl, "nzv": nzv, "suma": suma, "motiv": motiv}


def calculeaza_pozitia(an, luna, drept, editie, motiv_editie, clasa, inscriere, absenta, sarbatori, vacante):
    """
    One position of the statement.

    drept: {Tip, SumaSupliment}; editie: {VersiuneMetoda, valori: {Cod: Decimal}} of the month, or None with motiv_editie;
    clasa: {DataSfarsitCursuri, DataRezultateExamen} or None; inscriere: {FaraSocialaVara, PrezentExamen} or None;
    absenta: {NrNemotivate, Decizie, ActDecizie} or None (not confirmed); sarbatori: set of dates of the year, or an
    empty set when the year was never downloaded; vacante: the intervals of the school year.
    """
    tip = drept["Tip"]
    supliment = drept.get("SumaSupliment") is not None
    if editie is None:
        return _rezultat(None, None, None, motiv_editie)
    if editie["VersiuneMetoda"] != METODA:
        return _rezultat(None, None, None, "Ediția valorilor cere o metodă de calcul pe care această versiune K-BOT nu o are.")
    cuantum = cuantum_pentru(drept, editie)
    if not sarbatori:
        return _rezultat(None, None, None, "Zilele libere din %d nu sunt descărcate." % an)
    if not vacante:
        return _rezultat(None, None, None, "Vacanțele anului școlar nu sunt completate.")
    lucratoare = zile_lucratoare(an, luna, sarbatori)
    nzl = len(lucratoare)
    if nzl == 0:
        return _rezultat(0, 0, None, "Luna nu are zile lucrătoare.")
    if cuantum is None:
        return _rezultat(nzl, None, None, "Nu există un cuantum pentru bursa de %s în această lună." % TIPURI[tip])
    if clasa is None or inscriere is None:
        return _rezultat(nzl, None, None, "Elevul nu are clasă în această lună.")

    vacanta = {d for d in lucratoare if in_vacanta(d, vacante)}
    _, last = capete_luna(an, luna)
    sfarsit = clasa.get("DataSfarsitCursuri")
    examen_terminal = sfarsit is not None and last > sfarsit
    rezultate = clasa.get("DataRezultateExamen")
    prezent = inscriere.get("PrezentExamen")
    if examen_terminal:
        dupa_cursuri = {d for d in lucratoare if d > sfarsit}
        if dupa_cursuri:   # the month reaches past the end of the courses
            if prezent is None:
                return _rezultat(nzl, None, None, "Prezența la examen nu este confirmată.")
            if prezent and rezultate is None:
                return _rezultat(nzl, None, None, "Data rezultatelor examenului lipsește.")
            if prezent:
                # art. 5 (2)-(3): the exam session counts as courses until the results, nothing after them
                vacanta -= {d for d in dupa_cursuri if d <= rezultate}
                vacanta |= {d for d in dupa_cursuri if d > rezultate}
            else:
                vacanta |= dupa_cursuri
    nzv = len(vacanta)

    # absences: needed only in a month with courses; a written decision applies in any month
    zile_curs = nzl - nzv
    decizie = absenta.get("Decizie") if absenta else None
    if decizie == "S":
        act = (absenta.get("ActDecizie") or "").strip()
        return _rezultat(nzl, nzv, Decimal("0.00"), "Suspendată prin decizie%s." % (" (" + act + ")" if act else ""))
    if zile_curs > 0:
        if absenta is None:
            return _rezultat(nzl, nzv, None, "Absențele lunii nu sunt confirmate.")
        prag = editie["valori"].get("PRAG_ABSENTE_" + tip)
        if prag is None:
            return _rezultat(nzl, nzv, None, "Ediția valorilor nu are pragul de absențe pentru bursa de %s." % TIPURI[tip])
        if absenta["NrNemotivate"] >= prag and decizie != "R":
            return _rezultat(nzl, nzv, None, "Pragul de %d absențe nemotivate este atins și nu există o decizie." % prag)

    if tip == SOCIAL:
        if examen_terminal:
            # art. 15 (3)-(4): after the courses a terminal pupil is paid for the exam session, until the results
            first, _ = capete_luna(an, luna)
            if first > sfarsit:
                if not prezent:
                    return _rezultat(nzl, nzv, Decimal("0.00"), "Nu s-a prezentat la examen.")
                if first > rezultate:
                    return _rezultat(nzl, nzv, Decimal("0.00"), "Examen încheiat.")
            if prezent and rezultate is not None and rezultate < last:
                pana = sum(1 for d in lucratoare if d <= rezultate)
                return _rezultat(nzl, nzv, lei(cuantum * pana / nzl), "Examen: %d din %d zile lucrătoare până la rezultate." % (pana, nzl))
            if first > sfarsit:
                return _rezultat(nzl, nzv, lei(cuantum))
        if luna in LUNI_VARA:
            fara = inscriere.get("FaraSocialaVara")
            if fara is None:
                return _rezultat(nzl, nzv, None, "Situația pentru vacanța de vară nu este confirmată.")
            if fara:
                return _rezultat(nzl, nzv, Decimal("0.00"), "Fără bursă socială în vacanța de vară (art. 15).")
        return _rezultat(nzl, nzv, lei(cuantum))

    if nzv == 0:
        return _rezultat(nzl, nzv, lei(cuantum))
    if nzv == nzl:
        return _rezultat(nzl, nzv, Decimal("0.00"), "Vacanță toată luna.")
    if supliment:
        return _rezultat(nzl, nzv, lei(cuantum))
    if tip == MAME:
        return _rezultat(nzl, nzv, None, "Lună cu vacanță parțială: calculul pentru bursa de mame minore nu este stabilit.")
    # art. 21 (2): CB / NZL x (NZL - NZV)
    return _rezultat(nzl, nzv, lei(cuantum * (nzl - nzv) / nzl), "Vacanță: %d din %d zile lucrătoare." % (nzv, nzl))
