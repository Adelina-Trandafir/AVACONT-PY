# routes/avacont/introducere_date/salarii/stat_salvare.py
"""
Saving a pay roll (slice AV03-03; Access Salarii2015.SavStat_Click). Runs inside NoteC.salvare (one transaction, the lock of every accounting write).
Rows are changed IN PLACE (their numbers stay); nothing the window shows is changed without the operator knowing.

Rows (Access, operator 29.11.2026):
  - nothing with an amount = nothing to save (message);
  - a VA / PC / PN with an amount needs the amount of its ANG;
  - a line is kept when its amount is not zero; an ANG is kept when it has an amount and some line of its CLASSIFICATION has one; else it is not saved,
    without a message. Only the articles of a classification the operator changed are written.
Operations already booked on the rows (a saved pay roll):
  - a row with ONE operation whose amount differs from the row's (changed now or not) gives the operation the amount of the row; with 2 decimals the
    amounts are compared to the ban, without them rounded to the leu;
  - an emptied row loses its operation;
  - the questions are asked when a row is changed (stat_intrebari.py); here only a change that carries no «yes» is asked about;
  - a row with more operations cannot be changed;
  - an operation in a closed month, paid or with an ordonantare, and a line with EDUSAL payments that would go, stop the whole save.
"""
import hashlib
import logging
from decimal import Decimal

from ..operatii import NoteC
from . import stat_incarcare
from .stat_calcul import MESAJ_MAI_MULTE_OPERATII
from .stat_intrebari import cod_modificare, cod_stergere, difera, text_intrebare, text_modificare, text_stergere
from .stat_model import PC, PN, TIP_DIN_FEL, VA, Antet, StatEroare, bani, nz, versiune

logger = logging.getLogger(__name__)

MESAJ_FARA_DATE = "Nu ați introdus date. Nu aveți ce salva!"
MESAJ_SCHIMBAT = "Statul, șablonul sau operațiile lui s-au schimbat între timp. Reîncărcați statul. Nu s-a salvat nimic."
MESAJ_FARA_OPERATII = ("Există înregistrări în statul de salarii care NU AU OPERAȚII CONTABILE corespondente! "
                       "Nu uitați să le adăugați, dacă este cazul!")


def _pune_sumele(stat, sume):
    """Writes the amounts of the window on the model; returns the keys of the rows that changed, after checking them."""
    randuri = stat.randuri_dupa_cheie()
    if set(sume) != set(randuri):
        raise StatEroare(MESAJ_SCHIMBAT, "SCHIMBAT")
    schimbate = set()
    for cheie, (art, rand) in randuri.items():
        noua = sume[cheie]
        if noua == rand.suma:
            continue
        eroare = art.eroare or rand.eroare
        if eroare:
            raise StatEroare("%s: %s" % (art.nume(rand), eroare), "RAND_CU_EROARE")
        if len(rand.operatii) > 1:
            raise StatEroare(MESAJ_MAI_MULTE_OPERATII % art.nume(rand), "MAI_MULTE_OPERATII")
        if noua is not None and noua != noua.quantize(Decimal(1).scaleb(-stat.antet.zecimale)):
            raise StatEroare("%s: suma %s are mai multe zecimale decât statul (%d)." % (art.nume(rand), bani(noua), stat.antet.zecimale), "ZECIMALE")
        rand.suma = noua
        schimbate.add(cheie)
    return schimbate


def _ce_ramane(stat, schimbate):
    """(articles to write, {key: does the row stay}) after the checks between rows."""
    if not any(nz(r.suma) != 0 for a in stat.articole for r in a.randuri()):
        raise StatEroare(MESAJ_FARA_DATE, "FARA_DATE", 400)
    atinse = {a.id_clsf for a in stat.articole if any(r.cheie in schimbate for r in a.randuri())}
    cu_detalii = {a.id_clsf for a in stat.articole if any(nz(r.suma) != 0 for r in a.linii)}
    de_scris, ramane = [], {}
    for art in stat.articole:
        if art.id_clsf not in atinse:
            for r in art.randuri():
                ramane[r.cheie] = r.salvat
            continue
        if art.ang.suma is None and any(nz(r.suma) != 0 for r in art.linii):
            raise StatEroare("Articolul %s «%s» are sume la VA / PC / PN, dar ANG este gol. Completați suma ANG." % (art.clasificatie, art.explicatie),
                             "ANG_GOL")
        pn = art.de_felul(PN)
        if any(r.cheie in schimbate for r in pn) and len({r.suma for r in pn}) > 1:
            raise StatEroare("Articolul %s «%s»: rândurile PN trebuie să aibă aceeași sumă." % (art.clasificatie, art.explicatie), "PN_DIFERITE")
        ramane[art.ang.cheie] = art.ang.suma is not None and art.id_clsf in cu_detalii
        for r in art.linii:
            ramane[r.cheie] = nz(r.suma) != 0
        de_scris.append(art)
    return de_scris, ramane


def _planul_operatiilor(stat, schimbate, ramane):
    """([(article, row, IdOper, old amount, new amount)], [(article, row, IdOper, amount)]): the operations to change and the ones to delete."""
    modificari, stergeri = [], []
    for art in stat.articole:
        for r in art.randuri():
            if not r.operatii:
                continue
            suma = r.suma if ramane[r.cheie] else None
            # Emptied now: the amount was changed to nothing, or the ANG goes because its classification has no line left.
            golit = (not ramane[r.cheie] or nz(suma) == 0) and (r.cheie in schimbate or not ramane[r.cheie])
            if len(r.operatii) > 1:
                if golit:
                    raise StatEroare(MESAJ_MAI_MULTE_OPERATII % art.nume(r), "MAI_MULTE_OPERATII")
                continue
            id_oper, inregistrat = r.operatii[0]
            if golit:
                stergeri.append((art, r, id_oper, inregistrat))
            elif nz(suma) != 0 and difera(suma, inregistrat, stat.antet.zecimale):
                modificari.append((art, r, id_oper, inregistrat, suma))
    return modificari, stergeri


def _verifica_edusal(cursor, stat, ramane):
    pleaca = {r.id_linie: (a, r) for a in stat.articole for r in a.linii if r.id_linie is not None and not ramane[r.cheie]}
    if not pleaca:
        return
    cursor.execute("SELECT IdSalariiLinie, COUNT(*) AS N FROM TZ_SalariiEdusal WHERE IdSalariiLinie IN (" + ", ".join(["%s"] * len(pleaca)) + ") "
                   "GROUP BY IdSalariiLinie", list(pleaca))
    for gasit in cursor.fetchall():
        art, rand = pleaca[gasit["IdSalariiLinie"]]
        raise StatEroare("%s are %d plăți din fișierul EDUSAL și nu poate fi golit. Nu s-a salvat nimic." % (art.nume(rand), gasit["N"]), "EDUSAL")


def _confirma(confirmari, modificari, stergeri):
    """Asks about the operations the operator has not said «yes» to when changing the rows (a row left untouched whose operation has another amount). The
    code of the question carries the exact list, so a «yes» is valid only for what was shown."""
    spuse = {c for c in confirmari if isinstance(c, str)}
    schimbari = [(cod_modificare(i, nou), text_modificare(a.nume(r), vechi, nou)) for a, r, i, vechi, nou in modificari]
    sterse = [(cod_stergere(i), text_stergere(a.nume(r), s)) for a, r, i, s in stergeri]
    de_modificat = [(c, t) for c, t in schimbari if c not in spuse]
    de_sters = [(c, t) for c, t in sterse if c not in spuse]
    intrebare = text_intrebare([t for _, t in de_modificat], [t for _, t in de_sters])
    if intrebare is None:
        return
    semn = repr([c for c, _ in de_modificat + de_sters])
    cod = "OPERATII_SALARII:" + hashlib.sha256(semn.encode("utf-8")).hexdigest()[:16]
    NoteC.confirma(confirmari, cod, intrebare)


def _sterge_randurile(cursor, stat, ramane):
    """The saved rows that go: the links to a VA that goes are cut first, then PC lines, the other lines, the ANG rows."""
    pleaca = [r for a in stat.articole for r in a.linii if r.id_linie is not None and not ramane[r.cheie]]
    pleaca_id = {r.id_linie for r in pleaca}
    for a in stat.articole:
        for r in a.de_felul(PC):
            if r.id_linie is not None and ramane[r.cheie] and r.id_va_salvat in pleaca_id:
                cursor.execute("UPDATE TZ_Salarii_Stat_Linii SET IDLVA = NULL WHERE IdSalariiLinie = %s", (r.id_linie,))
                r.id_va_salvat = None
    for r in sorted(pleaca, key=lambda x: x.fel != PC):
        cursor.execute("DELETE FROM TZ_Salarii_Stat_Linii WHERE IdSalariiLinie = %s", (r.id_linie,))
    for a in stat.articole:
        if a.ang.id_salarii is not None and not ramane[a.ang.cheie]:
            cursor.execute("DELETE FROM TZ_Salarii_Stat WHERE IdSalarii = %s", (a.ang.id_salarii,))


def _scrie_articol(cursor, id_stat, art, schimbate, ramane):
    """The rows of one article that stay: new ones are added, changed ones get their amount; the PC lines point at the saved VA lines."""
    ang = art.ang
    if not ramane[ang.cheie]:
        return
    if ang.id_salarii is None:
        cursor.execute("INSERT INTO TZ_Salarii_Stat (IdSalariiH, IDS, IdClsf, Explicatie, IdContDebit, IdPartDebit, IdContCredit, IdPartCredit, Suma) "
                       "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                       (id_stat, art.ids, art.id_clsf, ang.explicatie, ang.cont_debit, ang.part_debit, ang.cont_credit, ang.part_credit, ang.suma))
        ang.id_salarii = cursor.lastrowid
    elif ang.cheie in schimbate:
        cursor.execute("UPDATE TZ_Salarii_Stat SET Suma = %s WHERE IdSalarii = %s", (ang.suma, ang.id_salarii))
    linii_va = {r.idl: r for r in art.de_felul(VA)}
    noi_va = set()
    for r in sorted((x for x in art.linii if ramane[x.cheie]), key=lambda x: x.fel == PC):
        va = linii_va.get(r.idl_va) if r.fel == PC else None
        id_va = va.id_linie if va is not None and ramane[va.cheie] else None
        if r.id_linie is None:
            cursor.execute("INSERT INTO TZ_Salarii_Stat_Linii (IdSalarii, IDL, Fel, IDLVA, Explicatie, IdContDebit, IdPartDebit, IdContCredit, IdPartCredit, "
                           "EsteCM, Suma, Ordine) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                           (ang.id_salarii, r.idl, TIP_DIN_FEL[r.fel], id_va, r.explicatie, r.cont_debit, r.part_debit, r.cont_credit, r.part_credit,
                            int(r.este_cm), r.suma, r.ordine))
            r.id_linie = cursor.lastrowid
            if r.fel == VA:
                noi_va.add(r.idl)
            continue
        if r.cheie in schimbate:
            cursor.execute("UPDATE TZ_Salarii_Stat_Linii SET Suma = %s WHERE IdSalariiLinie = %s", (r.suma, r.id_linie))
        # A saved PC whose VA line is added only now gets its link.
        if va is not None and va.idl in noi_va and id_va is not None and r.eroare is None:
            cursor.execute("UPDATE TZ_Salarii_Stat_Linii SET IDLVA = %s WHERE IdSalariiLinie = %s", (id_va, r.id_linie))


def salveaza(cursor, user, cerere):
    """cerere: antet (Antet of the request), versiune, sume {key: Decimal | None}, confirmari. Returns the answer of the route."""
    cerut: Antet = cerere["antet"]
    # A saved pay roll keeps its saved header (form, month, year, decimals are fixed, as in Access); only the explanation comes from the request.
    antet = cerut if cerut.id_stat is None else stat_incarcare.antet_salvat(cursor, cerut.id_stat, blocheaza=True)
    stat = stat_incarcare.incarca(cursor, antet)
    explicatie_noua = cerut.explicatie
    if versiune(stat) != cerere["versiune"]:
        raise StatEroare(MESAJ_SCHIMBAT, "SCHIMBAT")
    nou = stat.antet.id_stat is None
    schimbate = _pune_sumele(stat, cerere["sume"])
    de_scris, ramane = _ce_ramane(stat, schimbate)
    modificari, stergeri = _planul_operatiilor(stat, schimbate, ramane)
    _verifica_edusal(cursor, stat, ramane)
    for art, r, id_oper, _, _ in modificari:
        NoteC.verifica_operatie_salarii(cursor, id_oper, art.nume(r), True)
    for art, r, id_oper, _ in stergeri:
        NoteC.verifica_operatie_salarii(cursor, id_oper, art.nume(r), False)
    _confirma(cerere["confirmari"], modificari, stergeri)

    if nou:
        a = stat.antet
        cursor.execute("INSERT INTO TZ_Salarii (IdSubunitate, ClsfF, An, Luna, Explicatie, Zecimale, UN) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                       (a.id_subunitate, a.clsff, a.an, a.luna, explicatie_noua, a.zecimale, user))
        id_stat = cursor.lastrowid
    else:
        id_stat = stat.antet.id_stat
        if explicatie_noua != stat.antet.explicatie:
            cursor.execute("UPDATE TZ_Salarii SET Explicatie = %s WHERE IdSalariiH = %s", (explicatie_noua, id_stat))
        # The operations first: a row cannot go while an operation points at it.
        NoteC.modifica_operatii_salarii(cursor, id_stat, [(i, n) for _, _, i, _, n in modificari], [i for _, _, i, _ in stergeri])
    _sterge_randurile(cursor, stat, ramane)
    for art in de_scris:
        _scrie_articol(cursor, id_stat, art, schimbate, ramane)

    fara_operatii = not nou and any(ramane[r.cheie] and nz(r.suma) != 0 and not r.operatii for a in stat.articole for r in a.randuri())
    return {"idsalariih": id_stat, "operatii_modificate": len(modificari), "operatii_sterse": len(stergeri),
            "mesaj": MESAJ_FARA_OPERATII if fara_operatii else None}
