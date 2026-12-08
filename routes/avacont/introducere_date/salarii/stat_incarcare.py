# routes/avacont/introducere_date/salarii/stat_incarcare.py
"""
Loading a pay roll (slice AV03-03; Access Salarii_Nou_Ang / Salarii_Nou_EvPcPn for a new one, Incarca_Salarii_2022 / ...2022N for a saved one).

New pay roll: the articles of the subunit's salary template. Saved pay roll: the saved rows AS THEY ARE (accounts, partners and text are never recomputed),
plus the template rows added since. In both cases a template article is offered only when its classification exists for the form and it has at least one PC
(operator, 29.11.2026: the new pay roll is filtered like the saved one). What is left out is reported.

The account of a template row (operator, 29.11.2026): the account split by the classification (the split the base account asks for); when it does not exist,
the plain account (no ClsfF, no ClsfE); when neither exists, the ROW carries an error and the others work. An inactive account does not exist. Partners are
copied from the template exactly as they are.
"""
import logging

from ..operatii import NoteC
from .stat_model import ANG, FEL_DIN_TIP, ORDINE_FEL, PC, VA, Antet, Articol, Rand, Stat, StatEroare

logger = logging.getLogger(__name__)


def _marcaje(valori):
    return ", ".join(["%s"] * len(valori))


def antet_salvat(cursor, id_stat, blocheaza=False):
    """The saved header, or a refusal."""
    cursor.execute("SELECT IdSalariiH, IdSubunitate, ClsfF, An, Luna, Explicatie, Zecimale FROM Salarii WHERE IdSalariiH = %s"
                   + (" FOR UPDATE" if blocheaza else ""), (id_stat,))
    r = cursor.fetchone()
    if r is None:
        raise StatEroare("Statul de salarii nu mai există. Reîncărcați lista.", "STAT_LIPSA", 404)
    return Antet(r["IdSalariiH"], r["IdSubunitate"], r["ClsfF"], r["An"], r["Luna"], r["Explicatie"], r["Zecimale"])


class _Conturi:
    """The active accounts without analytic of one sector+source, and which split each base account asks for."""

    def __init__(self, cursor, sursa_sector):
        cursor.execute("SELECT IdCont, Cont, ClsfF, ClsfE, SimbolCont FROM TZ_PlanCont WHERE SursaSector = %s AND Activ = 1 AND COALESCE(Analitic, '') = ''",
                       (sursa_sector,))
        self._plan = {(r["Cont"], r["ClsfF"] or None, r["ClsfE"] or None): (r["IdCont"], r["SimbolCont"]) for r in cursor.fetchall()}
        cursor.execute("SELECT Simbol, COALESCE(CLSFF, 0) AS F, COALESCE(CLSFE, 0) AS E FROM AVACONT_COMUN.DefaCont")
        self._cere = {r["Simbol"]: (bool(r["F"]), bool(r["E"])) for r in cursor.fetchall()}

    def compune(self, baza, clsff, clsfe):
        """(IdCont, symbol) of the base account for the classification, else of the plain base account, else None."""
        cere_f, cere_e = self._cere.get(baza, (False, False))
        for cheie in ((baza, clsff if cere_f else None, clsfe if cere_e else None), (baza, None, None)):
            gasit = self._plan.get(cheie)
            if gasit is not None:
                return gasit
        return None


def _rand_din_sablon(conturi, fel, ids, idl, t, clsff, clsfe):
    """A row not saved yet, composed from a template article (ANG) or line."""
    debit = conturi.compune(t["ContDebit"], clsff, clsfe)
    credit = conturi.compune(t["ContCredit"], clsff, clsfe)
    lipsa = [("debit", t["ContDebit"])] if debit is None else []
    lipsa += [("credit", t["ContCredit"])] if credit is None else []
    eroare = None
    if lipsa:
        eroare = "; ".join("contul de %s %s nu există (activ) în planul de conturi, nici pe clasificație, nici simplu" % x for x in lipsa)
        eroare = eroare[0].upper() + eroare[1:] + "."
    return Rand(cheie=("A%d" % ids) if fel == ANG else ("L%d" % idl), fel=fel, ids=ids, idl=idl, explicatie=t["Explicatie"],
                cont_debit=debit[0] if debit else None, cont_credit=credit[0] if credit else None,
                baza_debit=t["ContDebit"], baza_credit=t["ContCredit"], part_debit=t["IdPartDebit"], part_credit=t["IdPartCredit"],
                simbol_debit=debit[1] if debit else str(t["ContDebit"]), simbol_credit=credit[1] if credit else str(t["ContCredit"]),
                este_cm=bool(t.get("EsteCM")), ordine=t.get("Ordine") or 0, idl_va=t.get("IDLVA") if fel == PC else None, eroare=eroare)


def _sablon(cursor, id_subunitate, ids_salvate):
    """{IDS: article with "linii"}: the template of the subunit, plus the articles a saved pay roll uses."""
    conditie, valori = "IdSubunitate = %s", [id_subunitate]
    if ids_salvate:
        conditie = "(" + conditie + " OR IDS IN (" + _marcaje(ids_salvate) + "))"
        valori += sorted(ids_salvate)
    cursor.execute("SELECT IDS, IdSubunitate, Clasificatie, Explicatie, ContDebit, ContCredit, IdPartDebit, IdPartCredit FROM Sablon_Salarii "
                   "WHERE " + conditie + " ORDER BY Clasificatie, IDS", valori)
    articole = {r["IDS"]: dict(r, linii=[]) for r in cursor.fetchall()}
    if articole:
        cursor.execute("SELECT IDL, IDS, Tip, IDLVA, Ordine, Explicatie, ContDebit, ContCredit, IdPartDebit, IdPartCredit, EsteCM FROM Sablon_SalariiLinie "
                       "WHERE IDS IN (" + _marcaje(articole) + ") ORDER BY IDS, Tip, Ordine, IDL", list(articole))
        for r in cursor.fetchall():
            articole[r["IDS"]]["linii"].append(r)
    return articole


def _clasificatii(cursor, antet, sursa_sector, capitol):
    """{ClsfE: [rows]}: the classifications of the subunit's chapter, the form, the sector+source and the year."""
    cursor.execute("SELECT IDClsf, Clsf, ClsfF, ClsfE FROM Clasificatii WHERE Capitol = %s AND SS = %s AND ClsfF = %s AND IdUnitate IN ("
                   + NoteC.SQL_UNITATI_SURSEI + " AND Proiect = 0) ORDER BY IDClsf", (capitol, sursa_sector, antet.clsff, sursa_sector, antet.an))
    rezultat = {}
    for r in cursor.fetchall():
        rezultat.setdefault(r["ClsfE"], []).append(r)
    return rezultat


_SQL_PARTI = ("pd.SimbolCont AS SimbolDebit, pd.Cont AS BazaDebit, pc.SimbolCont AS SimbolCredit, pc.Cont AS BazaCredit")
_SQL_CONTURI = ("JOIN TZ_PlanCont pd ON pd.IdCont = r.IdContDebit JOIN TZ_PlanCont pc ON pc.IdCont = r.IdContCredit ")


def _salvate(cursor, id_stat):
    """({IDS: ANG row}, {IdSalarii: [line rows]}) of a saved pay roll."""
    cursor.execute("SELECT r.IdSalarii, r.IDS, r.IdClsf, c.Clsf, c.ClsfF, c.ClsfE, r.Explicatie, r.IdContDebit, r.IdPartDebit, r.IdContCredit, "
                   "r.IdPartCredit, r.Suma, " + _SQL_PARTI + " FROM Salarii_Stat r JOIN Clasificatii c ON c.IDClsf = r.IdClsf " + _SQL_CONTURI
                   + "WHERE r.IdSalariiH = %s ORDER BY c.Clsf, r.IdSalarii", (id_stat,))
    ang = {r["IDS"]: r for r in cursor.fetchall()}
    cursor.execute("SELECT r.IdSalariiLinie, r.IdSalarii, r.IDL, r.Fel, r.IDLVA, r.Explicatie, r.IdContDebit, r.IdPartDebit, r.IdContCredit, "
                   "r.IdPartCredit, r.EsteCM, r.Suma, r.Ordine, " + _SQL_PARTI + " FROM Salarii_Stat_Linii r JOIN Salarii_Stat h "
                   "ON h.IdSalarii = r.IdSalarii " + _SQL_CONTURI + "WHERE h.IdSalariiH = %s ORDER BY r.IdSalarii, r.Ordine, r.IdSalariiLinie", (id_stat,))
    linii = {}
    for r in cursor.fetchall():
        linii.setdefault(r["IdSalarii"], []).append(r)
    return ang, linii


def _rand_salvat(fel, ids, idl, r, **in_plus):
    return Rand(cheie=("A%d" % ids) if fel == ANG else ("L%d" % idl), fel=fel, ids=ids, idl=idl, explicatie=r["Explicatie"],
                cont_debit=r["IdContDebit"], cont_credit=r["IdContCredit"], baza_debit=r["BazaDebit"], baza_credit=r["BazaCredit"],
                part_debit=r["IdPartDebit"], part_credit=r["IdPartCredit"], simbol_debit=r["SimbolDebit"], simbol_credit=r["SimbolCredit"],
                suma=r["Suma"], **in_plus)


def _articol_salvat(conturi, rand, linii_salvate, sablon):
    """An article of a saved pay roll: its saved rows, then the template lines added since (composed with the SAVED classification)."""
    ids = rand["IDS"]
    ang = _rand_salvat(ANG, ids, None, rand, id_salarii=rand["IdSalarii"])
    art = Articol(ids, rand["IdClsf"], rand["Clsf"], rand["Explicatie"], ang)
    din_sablon = {t["IDL"]: t for t in (sablon["linii"] if sablon else [])}
    idl_dupa_linie = {l["IdSalariiLinie"]: l["IDL"] for l in linii_salvate}
    for l in linii_salvate:
        fel = FEL_DIN_TIP[l["Fel"]]
        idl_va = None
        if fel == PC:
            # The saved link; a PC saved without its VA row keeps the link of the template.
            idl_va = idl_dupa_linie.get(l["IDLVA"]) if l["IDLVA"] else (din_sablon.get(l["IDL"]) or {}).get("IDLVA")
        art.linii.append(_rand_salvat(fel, ids, l["IDL"], l, id_linie=l["IdSalariiLinie"], id_va_salvat=l["IDLVA"], idl_va=idl_va,
                                      este_cm=bool(l["EsteCM"]), ordine=l["Ordine"]))
    salvate = {l["IDL"] for l in linii_salvate}
    for idl, t in din_sablon.items():
        if idl not in salvate:
            art.linii.append(_rand_din_sablon(conturi, FEL_DIN_TIP[t["Tip"]], ids, idl, t, rand["ClsfF"], rand["ClsfE"]))
    return art


def _verifica_articol(art):
    """The errors that come from the shape of an article."""
    # Two PC cannot pay the same VA (the table does not allow it): the one that comes second carries the error.
    platite = {}
    for r in sorted(art.de_felul(PC), key=lambda x: (not x.salvat, x.ordine, x.idl)):
        if r.idl_va is None:
            continue
        if r.idl_va in platite and r.eroare is None:
            r.eroare = "Alt PC plătește aceeași VA («%s»). Corectați șablonul." % platite[r.idl_va]
        platite.setdefault(r.idl_va, r.explicatie)
    numar_pc = len(art.de_felul(PC))
    if art.eroare is None and not art.de_felul(VA) and numar_pc != 1:
        art.eroare = "Un ANG fără VA trebuie să aibă exact un PC (are %d). Corectați șablonul." % numar_pc
    if art.eroare is None:
        art.eroare = art.ang.eroare
    art.linii.sort(key=lambda r: (ORDINE_FEL[r.fel], r.ordine, r.idl))


def _operatii(cursor, stat):
    """The accounting operations already booked on each saved row."""
    ang = {a.ang.id_salarii: a.ang for a in stat.articole if a.ang.id_salarii is not None}
    linii = {r.id_linie: r for a in stat.articole for r in a.linii if r.id_linie is not None}
    for coloana, randuri in (("IdSalarii", ang), ("IdSalariiLinie", linii)):
        if not randuri:
            continue
        cursor.execute("SELECT o." + coloana + " AS Cheie, o.IdOper, (SELECT SUM(x.Suma) FROM TZ_Debit x WHERE x.IdOper = o.IdOper) AS Suma "
                       "FROM TZ_Oper o WHERE o." + coloana + " IN (" + _marcaje(randuri) + ") ORDER BY o.IdOper", list(randuri))
        for r in cursor.fetchall():
            randuri[r["Cheie"]].operatii.append((r["IdOper"], r["Suma"]))


def _parteneri(cursor, stat):
    ids = {p for a in stat.articole for r in a.randuri() for p in (r.part_debit, r.part_credit) if p is not None}
    if ids:
        cursor.execute("SELECT IdPartener, CodPartener, DenumirePartener FROM Parteneri WHERE IdPartener IN (" + _marcaje(ids) + ")", sorted(ids))
        stat.parteneri = {r["IdPartener"]: (r["CodPartener"] or "", r["DenumirePartener"] or "") for r in cursor.fetchall()}


def _nume_conturi(cursor, stat):
    """The names of the accounts of the rows, for the window (slice AV03-06)."""
    ids = {c for a in stat.articole for r in a.randuri() for c in (r.cont_debit, r.cont_credit) if c is not None}
    if ids:
        cursor.execute("SELECT IdCont, Denumire FROM TZ_PlanCont WHERE IdCont IN (" + _marcaje(ids) + ")", sorted(ids))
        stat.conturi = {r["IdCont"]: r["Denumire"] or "" for r in cursor.fetchall()}


def incarca(cursor, antet):
    """The pay roll of a header (saved: antet.id_stat; new: no id_stat). `cursor` is a dictionary cursor."""
    sub = NoteC.subunitate_pentru(cursor, None, antet.id_subunitate)
    stat = Stat(antet, sub["SursaSector"], sub["Capitol"])
    ang_salvate, linii_salvate = _salvate(cursor, antet.id_stat) if antet.id_stat is not None else ({}, {})
    sablon = _sablon(cursor, antet.id_subunitate, set(ang_salvate))
    clasificatii = _clasificatii(cursor, antet, stat.sursa_sector, stat.capitol)
    conturi = _Conturi(cursor, stat.sursa_sector)
    for ids, rand in ang_salvate.items():
        stat.articole.append(_articol_salvat(conturi, rand, linii_salvate.get(rand["IdSalarii"], []), sablon.get(ids)))
    for ids, t in sablon.items():
        if ids in ang_salvate or t["IdSubunitate"] != antet.id_subunitate:
            continue
        gasite = clasificatii.get(t["Clasificatie"].replace(".", ""), [])
        if not gasite:
            stat.lasate_afara.append((t["Clasificatie"], t["Explicatie"], "Clasificația nu există pe forma aleasă."))
            continue
        if not any(l["Tip"] == "VIRAMENT" for l in t["linii"]):
            stat.lasate_afara.append((t["Clasificatie"], t["Explicatie"], "Articolul nu are niciun PC în șablon."))
            continue
        c = gasite[0]
        ang = _rand_din_sablon(conturi, ANG, ids, None, t, c["ClsfF"], c["ClsfE"])
        art = Articol(ids, c["IDClsf"], c["Clsf"], t["Explicatie"], ang)
        if len(gasite) > 1:
            art.eroare = "Există %d clasificații %s pentru acest an și sursă." % (len(gasite), c["Clsf"])
        art.linii = [_rand_din_sablon(conturi, FEL_DIN_TIP[l["Tip"]], ids, l["IDL"], l, c["ClsfF"], c["ClsfE"]) for l in t["linii"]]
        stat.articole.append(art)
    for art in stat.articole:
        _verifica_articol(art)
    stat.articole.sort(key=lambda a: (a.clasificatie, a.ids))
    _operatii(cursor, stat)
    _parteneri(cursor, stat)
    _nume_conturi(cursor, stat)
    return stat


def forme(cursor, sub, an):
    """The forms the subunit can have a pay roll on: the functional classifications of its chapter in the year."""
    cursor.execute("SELECT DISTINCT c.ClsfF, f.Denumire FROM Clasificatii c LEFT JOIN AVACONT_COMUN.DefaClsfF f ON f.ClsfF = c.ClsfF "
                   "WHERE c.Capitol = %s AND c.SS = %s AND c.IdUnitate IN (" + NoteC.SQL_UNITATI_SURSEI + " AND Proiect = 0) ORDER BY c.ClsfF",
                   (sub["Capitol"], sub["SursaSector"], sub["SursaSector"], an))
    return [{"clsff": r["ClsfF"], "denumire": (r["Denumire"] or "").strip()} for r in cursor.fetchall()]
