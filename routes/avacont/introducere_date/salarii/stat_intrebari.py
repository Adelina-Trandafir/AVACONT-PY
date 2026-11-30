# routes/avacont/introducere_date/salarii/stat_intrebari.py
"""
The questions about the accounting operations of a pay roll (slice AV03-03; operator 29.11.2026). No Flask and no database here.

A question is asked WHEN A ROW IS CHANGED (the calculation answers it), not at the save:
  - a row with one operation that gets another amount (written or calculated);
  - a row with an operation (ANG, VA, PC or PN) that is emptied or set to 0, or an ANG that is no longer kept because no line of its classification has an
    amount: the operation will be deleted.
The calculation gives one code for every operation it asks about; the window keeps the codes of the questions answered «yes» and sends them with the save.
The save asks only about what carries no such code, so no operation changes without a «yes».
"""
from decimal import ROUND_HALF_EVEN, Decimal

from .stat_model import bani, nz

CENT = Decimal("0.01")

MESAJ_STERGERE = "Rândul %s are operație contabilă asociată! Prin eliminarea sumei din stat, operația VA FI ȘTEARSĂ!"
INTREBARE_FINALA = "Doriți să continuați?"


def difera(suma_rand, suma_operatie, zecimale):
    """Does the operation have another amount than the row? With 2 decimals to the ban, else rounded to the leu (Access)."""
    if zecimale == 2:
        return nz(suma_rand) != nz(suma_operatie)
    leu = Decimal(1)
    return nz(suma_rand).quantize(leu, ROUND_HALF_EVEN) != nz(suma_operatie).quantize(leu, ROUND_HALF_EVEN)


def cod_modificare(id_oper, suma):
    return "MODIFICA:%d:%s" % (id_oper, nz(suma).quantize(CENT))


def cod_stergere(id_oper):
    return "STERGE:%d" % id_oper


def text_modificare(nume, vechi, nou):
    return "%s: operația de %s devine %s" % (nume, bani(vechi), bani(nou))


def text_stergere(nume, suma):
    return MESAJ_STERGERE % nume + " (operația de %s)" % bani(suma)


def text_intrebare(modificari, stergeri):
    """One question from the lines of the changed and of the deleted operations; None when there is nothing to ask."""
    bucati = []
    if modificari:
        bucati.append("Se modifică sumele operațiilor contabile:\n" + "\n".join(modificari))
    bucati += stergeri
    return "\n\n".join(bucati) + "\n\n" + INTREBARE_FINALA if bucati else None


def _sume_pastrate(articole, sume):
    """{key: the amount the save would keep} for the articles of one classification: an ANG without any line amount on its classification is not kept."""
    cu_detalii = any(nz(sume[r.cheie]) != 0 for a in articole for r in a.linii)
    pastrate = {r.cheie: sume[r.cheie] for a in articole for r in a.linii}
    for a in articole:
        pastrate[a.ang.cheie] = sume[a.ang.cheie] if cu_detalii else None
    return pastrate


def intrebare_pentru_schimbare(stat, art, sume_inainte):
    """(question | None, [codes]) after a calculation: what the change of the rows of the article does to the operations of the rows of its classification.
    sume_inainte: {key: amount before the change}."""
    articole = [a for a in stat.articole if a.id_clsf == art.id_clsf]
    inainte = _sume_pastrate(articole, sume_inainte)
    dupa = _sume_pastrate(articole, {r.cheie: r.suma for a in articole for r in a.randuri()})
    modificari, stergeri, coduri = [], [], []
    for a in articole:
        for r in a.randuri():
            if len(r.operatii) != 1 or dupa[r.cheie] == inainte[r.cheie]:
                continue
            id_oper, inregistrat = r.operatii[0]
            if nz(dupa[r.cheie]) == 0:
                stergeri.append(text_stergere(a.nume(r), inregistrat))
                coduri.append(cod_stergere(id_oper))
            elif difera(dupa[r.cheie], inregistrat, stat.antet.zecimale):
                modificari.append(text_modificare(a.nume(r), inregistrat, dupa[r.cheie]))
                coduri.append(cod_modificare(id_oper, dupa[r.cheie]))
    return text_intrebare(modificari, stergeri), coduri
