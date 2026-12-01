# routes/avacont/introducere_date/salarii/stat_arbore.py
"""
The tree of pay rolls (slice AV03-06; Access Salarii2019 and its query Salarii2021): every pay roll of the subunit, of every year, with the amount of
each kind, what is already booked of it and the state of each node.

Amounts as in Access: ANG / VA / PC are the sums of the rows; PN is the sum of the PN rows divided by 3 (one amount written on three rows). Booked = the
debit of the operations of the pay roll's documents of that kind. One difference decided by the operator (30.11.2026): PN is compared with the decimals of
the pay roll (Access rounded the booked PN to whole lei).
"""
from decimal import ROUND_HALF_EVEN, Decimal

from .stat_model import ANG, FEL_DIN_TIP, PC, PN, VA, ZERO

NIMIC, TOT, PARTIAL, DIFERIT = "nimic", "tot", "partial", "diferit"
FELURI = (ANG, VA, PC, PN)
TREI = Decimal(3)


def _rotunjit(valoare, zecimale):
    return valoare.quantize(Decimal(1).scaleb(-zecimale), rounding=ROUND_HALF_EVEN)


def stare_frunza(suma, inregistrat):
    """One kind of one pay roll: nothing booked, everything booked, or another amount."""
    if inregistrat == 0:
        return NIMIC
    return TOT if inregistrat == suma else DIFERIT


def stare_stat(sume, inregistrat):
    """The pay roll: nothing booked; everything; every kind either untouched or complete; else differences."""
    if sum(inregistrat.values(), ZERO) == 0:
        return NIMIC
    if all(inregistrat[f] == sume[f] for f in FELURI):
        return TOT
    if all((inregistrat[f] == 0 and sume[f] != 0) or inregistrat[f] == sume[f] for f in FELURI):
        return PARTIAL
    return DIFERIT


def _sume_pe_stat(cursor, sql, id_subunitate, fel_din_rand):
    """{IdSalariiH: {kind: sum}} of a query that gives IdSalariiH, Fel, Suma."""
    cursor.execute(sql, (id_subunitate,))
    rezultat = {}
    for r in cursor.fetchall():
        rezultat.setdefault(r["IdSalariiH"], {})[fel_din_rand(r["Fel"])] = r["Suma"] if r["Suma"] is not None else ZERO
    return rezultat


def state(cursor, id_subunitate):
    """The pay rolls of the subunit in the order of the tree: form, then the newest month first. `cursor` is a dictionary cursor."""
    cursor.execute("SELECT h.IdSalariiH, h.ClsfF, f.Denumire, h.An, h.Luna, h.Explicatie, h.Zecimale FROM TZ_Salarii h "
                   "LEFT JOIN AVACONT_COMUN.DefaClsfF f ON f.ClsfF = h.ClsfF WHERE h.IdSubunitate = %s "
                   "ORDER BY h.ClsfF, h.An DESC, h.Luna DESC, h.IdSalariiH DESC", (id_subunitate,))
    antete = cursor.fetchall()
    ang = _sume_pe_stat(cursor, "SELECT r.IdSalariiH, 'ANG' AS Fel, SUM(r.Suma) AS Suma FROM TZ_Salarii_Stat r "
                        "JOIN TZ_Salarii h ON h.IdSalariiH = r.IdSalariiH WHERE h.IdSubunitate = %s GROUP BY r.IdSalariiH",
                        id_subunitate, lambda fel: fel)
    linii = _sume_pe_stat(cursor, "SELECT r.IdSalariiH, l.Fel, SUM(l.Suma) AS Suma FROM TZ_Salarii_Stat_Linii l "
                          "JOIN TZ_Salarii_Stat r ON r.IdSalarii = l.IdSalarii JOIN TZ_Salarii h ON h.IdSalariiH = r.IdSalariiH "
                          "WHERE h.IdSubunitate = %s GROUP BY r.IdSalariiH, l.Fel", id_subunitate, FEL_DIN_TIP.__getitem__)
    inregistrate = _sume_pe_stat(cursor, "SELECT d.IdSalariiH, d.Fel, SUM(x.Suma) AS Suma FROM TZ_Documente d "
                                 "JOIN TZ_Salarii h ON h.IdSalariiH = d.IdSalariiH JOIN TZ_Oper o ON o.IdDocument = d.IdDocument "
                                 "JOIN TZ_Debit x ON x.IdOper = o.IdOper WHERE h.IdSubunitate = %s AND d.Fel IN ('ANG', 'VA', 'PC', 'PN') "
                                 "GROUP BY d.IdSalariiH, d.Fel", id_subunitate, str.upper)
    return [_stat(a, ang.get(a["IdSalariiH"], {}), linii.get(a["IdSalariiH"], {}), inregistrate.get(a["IdSalariiH"], {})) for a in antete]


def _stat(antet, ang, linii, inregistrat):
    zecimale = antet["Zecimale"]
    brute = {ANG: ang.get(ANG, ZERO), VA: linii.get(VA, ZERO), PC: linii.get(PC, ZERO), PN: linii.get(PN, ZERO)}
    sume = dict(brute)
    sume[PN] = _rotunjit(brute[PN] / TREI, zecimale)
    inreg = {f: inregistrat.get(f, ZERO) for f in FELURI}
    inreg[PN] = _rotunjit(inreg[PN] / TREI, zecimale)
    # The text of the pay roll is marked when the ANG is not covered by PC + PN (VA is not part of it, as Access).
    diferit = _rotunjit(sume[ANG], zecimale) - _rotunjit(sume[PC], zecimale) - sume[PN] != 0
    return {"idsalariih": antet["IdSalariiH"], "clsff": antet["ClsfF"], "formadenumire": (antet["Denumire"] or "").strip(), "an": antet["An"],
            "luna": antet["Luna"], "explicatie": antet["Explicatie"], "zecimale": zecimale, "ang": float(sume[ANG]), "va": float(sume[VA]),
            "pc": float(sume[PC]), "pn": float(sume[PN]), "arepn": brute[PN] != 0, "diferit": diferit, "stare": stare_stat(sume, inreg),
            "frunze": {f: stare_frunza(sume[f], inreg[f]) for f in FELURI}}
