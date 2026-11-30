# routes/avacont/introducere_date/salarii/stat_calcul.py
"""
The calculations of the pay roll (slice AV03-03; the ONLY copy: the window asks the server). No Flask and no database here.

The Access rules (Valoare_AfterUpdate of tmpSalarii, tmpSalariiS0/S1/S2), with the changes of the operator (29.11.2026). What is calculated is found
through the template: the rows of the article (IDS) and the PC that pays a VA (IDLVA). The «remaining PC» is the PC that pays no VA and whose debit account
(and partner) is the credit of the ANG, as in Access; every other PC without a VA is typed by hand.

  ANG written   remaining PC = ANG - all VA - PN. An emptied ANG changes nothing.
  VA written    refused when all VA would pass the ANG (ANG filled); its PC gets the same amount; remaining PC = ANG - VA - PN.
  PN written    the amount goes into every PN row and counts once; when VA + PN would pass the ANG, every PN becomes 0 (message); remaining PC = ANG - VA - PN.
  PC written    any PC may be overwritten; a warning when the amount differs from the calculated one.
A row booked on more than one operation is never changed, by hand or by the calculation. A change reaches only its own article.
"""
from .stat_model import ANG, PN, PC, VA, ZERO, StatEroare, bani, nz

MESAJ_PREA_MARE = "Valoare introdusă este prea mare!"
MESAJ_PN_PREA_MARE = "Suma introdusă este mai mare decât Angajamentul - Rețineri!"
MESAJ_MAI_MULTE_OPERATII = ("Rândul %s are mai mult de o singură operație contabilă asociată și nu mai poate fi modificat! "
                            "Ștergeți operațiile contabile și încercați din nou!")


def acelasi_cont(rand_debit, rand_credit):
    """Is the debit of `rand_debit` the credit of `rand_credit` (account and partner)? A missing account is compared by its base account."""
    if rand_debit.part_debit != rand_credit.part_credit:
        return False
    if rand_debit.cont_debit is not None and rand_credit.cont_credit is not None:
        return rand_debit.cont_debit == rand_credit.cont_credit
    return rand_debit.baza_debit == rand_credit.baza_credit


def total_va(art):
    return sum((nz(r.suma) for r in art.de_felul(VA)), ZERO)


def suma_pn(art):
    """The one amount of the PN rows. Rows saved with different amounts (old data): the one that pays from the account of the ANG, as in Access."""
    randuri = art.de_felul(PN)
    alese = [r for r in randuri if acelasi_cont(r, art.ang)] or randuri
    return next((r.suma for r in alese if r.suma is not None), ZERO)


def pc_de_rest(art):
    return [r for r in art.de_felul(PC) if r.idl_va is None and acelasi_cont(r, art.ang)]


def suma_calculata(art, rand):
    """What the calculation puts on a PC row, or None when that row is typed by hand (or there is nothing to calculate from)."""
    if rand.idl_va is not None:
        va = next((r for r in art.de_felul(VA) if r.idl == rand.idl_va), None)
        return None if va is None else nz(va.suma)
    if art.ang.suma is None or rand not in pc_de_rest(art):
        return None
    return art.ang.suma - total_va(art) - suma_pn(art)


def _poate_fi_modificat(art, rand):
    if len(rand.operatii) > 1:
        raise StatEroare(MESAJ_MAI_MULTE_OPERATII % art.nume(rand), "MAI_MULTE_OPERATII")


def _pune(art, rand, suma, avertismente):
    """The calculation writes an amount on a row."""
    if rand.suma == suma:
        return
    _poate_fi_modificat(art, rand)
    if rand.eroare is not None:
        avertismente.append("Suma calculată (%s) nu a fost pusă pe %s: %s" % (bani(suma), art.nume(rand), rand.eroare))
        return
    rand.suma = suma


def _rest(art, avertismente):
    rest = nz(art.ang.suma) - total_va(art) - suma_pn(art)
    for r in pc_de_rest(art):
        _pune(art, r, rest, avertismente)


def aplica(art, rand, suma):
    """Writes `suma` (Decimal or None) on `rand` of the article and calculates the rest. Returns the warnings; raises StatEroare when the amount is refused
    (the article must then be thrown away: it may be half changed)."""
    eroare = art.eroare or rand.eroare
    if eroare:
        raise StatEroare("%s: %s" % (art.nume(rand), eroare), "RAND_CU_EROARE")
    _poate_fi_modificat(art, rand)
    avertismente = []
    if rand.fel == ANG:
        rand.suma = suma
        if suma is not None:
            _rest(art, avertismente)
    elif rand.fel == VA:
        angajament = nz(art.ang.suma)
        if angajament != 0 and abs(total_va(art) - nz(rand.suma) + nz(suma)) > abs(angajament):
            raise StatEroare(MESAJ_PREA_MARE, "VA_PREA_MARE")
        rand.suma = suma
        for r in art.de_felul(PC):
            if r.idl_va == rand.idl:
                _pune(art, r, nz(suma), avertismente)
        _rest(art, avertismente)
    elif rand.fel == PN:
        randuri = art.de_felul(PN)
        for r in randuri:
            if r.eroare:
                raise StatEroare("%s: %s" % (art.nume(r), r.eroare), "RAND_CU_EROARE")
        if total_va(art) + nz(suma) > nz(art.ang.suma):
            avertismente.append(MESAJ_PN_PREA_MARE)
            suma = ZERO
        for r in randuri:
            if r.suma != suma:
                _poate_fi_modificat(art, r)
                r.suma = suma
        _rest(art, avertismente)
    else:
        rand.suma = suma
        calculat = suma_calculata(art, rand)
        if calculat is not None and nz(suma) != calculat:
            avertismente.append("Suma scrisă pe %s (%s) diferă de cea calculată (%s)." % (art.nume(rand), bani(nz(suma)), bani(calculat)))
    return avertismente


def totaluri(art):
    """The totals the window shows: the VA total without the medical leave rows (CM), and the box of the article (all PC + the PN paid from the account of
    the ANG), with «differs» when it is not the ANG (Access TotalPlati)."""
    va = sum((nz(r.suma) for r in art.de_felul(VA) if not r.este_cm), ZERO)
    plati = sum((nz(r.suma) for r in art.de_felul(PC)), ZERO) + sum((nz(r.suma) for r in art.de_felul(PN) if acelasi_cont(r, art.ang)), ZERO)
    return {"va": va, "plati": plati, "diferit": art.ang.suma is not None and plati != art.ang.suma}
