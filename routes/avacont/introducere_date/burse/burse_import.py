# routes/avacont/introducere_date/burse/burse_import.py
"""
The import of scholarships from an Excel file (slice AV20-06; plan docs/PLANS/PLAN_AV_BURSE.md §1.1, §5.1, §5.4). The Excel file is read on the client and
sent as rows; one sheet = one bank. This file checks the rows and writes them; the routes only read the request and answer.

    cerere = {sid, an, luna, foi: [{foaie, idbanca | None, banca, idpartener | None, conventie, randuri: [{rand, nrcrt, copil, titular, cnp, iban, suma, explicatie}]}]}

ALL OR NOTHING (operator, 02.12.2026): a single row with a wrong CNP, IBAN or amount stops the whole import: nothing is written, not even the month, and the
refusal lists every wrong row (sheet, Excel row, column, value, why) so the operator corrects the file and imports it again.

What is written (one transaction, the caller's):
  * the month (Burse_Luni) when the subunit does not have it yet;
  * the bank of every sheet: the one named by `idbanca`, else the one with the sheet's name, else a new one; the partner and the convention chosen on the sheet are
    set on it (decision D4);
  * the rows that are NOT already there: the fingerprint of a row (burse_reguli.amprenta) is counted in the file and in the month; a fingerprint with N rows in
    the file and M in the month adds N - M rows (never negative), so a file imported twice adds nothing and two identical rows of one file both come in (D13).
A row with the amount zero is left out (Access did the same) and counted. Names stay as they are in the file (diacritics too). The partner of a row is not looked
for here: it is found when the row is operated.
"""
import logging
from collections import Counter

from . import burse_reguli as reguli

logger = logging.getLogger(__name__)

EXPLICATIE_IMPLICITA = "Virament burse"   # Access: a row without explanation gets this
LIMITA_TEXT = 255


class ImportEroare(Exception):
    """A refusal the operator can act on; `erori` lists the wrong rows of the file (empty for a refusal of the request itself)."""

    def __init__(self, message, status=400, erori=None):
        super().__init__(message)
        self.status = status
        self.erori = erori or []


def _text(valoare):
    return "" if valoare is None else str(valoare).strip()


def _eroare(erori, foaie, rand, camp, valoare, motiv):
    erori.append({"foaie": foaie, "rand": rand, "camp": camp, "valoare": valoare, "motiv": motiv})


def verifica(cerere):
    """The rows of the request, cleaned and checked: [(sheet index, row)] in file order, plus the zero rows left out per sheet.
    Raises ImportEroare with EVERY wrong row when there is one."""
    foi = cerere["foi"]
    if not isinstance(foi, list) or not foi:
        raise ImportEroare("Fișierul nu are nicio foaie de importat.")
    erori = []
    randuri = []
    zero = Counter()
    numele_foilor = set()
    for index, foaie in enumerate(foi):
        if not isinstance(foaie, dict):
            raise ImportEroare("O foaie a fișierului nu este validă.")
        nume = _text(foaie.get("foaie")) or ("foaia %d" % (index + 1))
        if nume.casefold() in numele_foilor:
            raise ImportEroare("Foaia «%s» apare de două ori." % nume)
        numele_foilor.add(nume.casefold())
        if not isinstance(foaie.get("randuri"), list):
            raise ImportEroare("Foaia «%s» nu are rânduri valide." % nume)
        for r in foaie["randuri"]:
            if not isinstance(r, dict):
                raise ImportEroare("Un rând al foii «%s» nu este valid." % nume)
            rand = r.get("rand")
            copil, titular, explicatie = _text(r.get("copil")), _text(r.get("titular")), _text(r.get("explicatie"))
            cnp, iban = reguli.curata_cnp(r.get("cnp")), reguli.curata_iban(r.get("iban"))
            suma = reguli.suma_din(r.get("suma"))
            gresit = len(erori)
            if suma is None:
                _eroare(erori, nume, rand, "Suma", _text(r.get("suma")), "Suma nu este un număr cu cel mult două zecimale.")
            elif suma == 0:
                zero[index] += 1
                continue
            elif suma < 0:
                _eroare(erori, nume, rand, "Suma", _text(r.get("suma")), "Suma trebuie să fie pozitivă.")
            motiv = reguli.motiv_cnp(cnp)
            if motiv:
                _eroare(erori, nume, rand, "CNP", cnp, motiv)
            motiv = reguli.motiv_iban(iban)
            if motiv:
                _eroare(erori, nume, rand, "IBAN", iban, motiv)
            for camp, valoare in (("Copil", copil), ("Titular", titular), ("Explicație", explicatie)):
                if len(valoare) > LIMITA_TEXT:
                    _eroare(erori, nume, rand, camp, valoare[:40] + "…", "Textul are peste %d de caractere." % LIMITA_TEXT)
            if len(erori) == gresit:
                explicatie = explicatie or EXPLICATIE_IMPLICITA
                randuri.append((index, {"rand": rand, "nrcrt": r.get("nrcrt"), "copil": copil, "titular": titular, "cnp": cnp, "iban": iban, "suma": suma,
                                        "explicatie": explicatie, "amprenta": reguli.amprenta(cnp, copil, iban, suma, explicatie)}))
    if erori:
        raise ImportEroare("Importul nu s-a făcut: %d rânduri ale fișierului sunt greșite. Corectați fișierul și importați-l din nou." % len(erori),
                           erori=erori)
    return randuri, zero


def _nr_crt(valoare):
    try:
        return int(str(valoare).strip()) if valoare is not None and str(valoare).strip() != "" else None
    except ValueError:
        return None


def _luna(cursor, sid, an, luna):
    cursor.execute("SELECT IdLuna FROM Burse_Luni WHERE IdSubunitate = %s AND An = %s AND Luna = %s ORDER BY IdLuna LIMIT 1 FOR UPDATE",
                   (sid, an, luna))   # BRS0-02: the takeover of a statement writes into the same month
    existenta = cursor.fetchone()
    if existenta is not None:
        return existenta["IdLuna"], False
    cursor.execute("INSERT INTO Burse_Luni (IdSubunitate, An, Luna) VALUES (%s, %s, %s)", (sid, an, luna))
    return cursor.lastrowid, True


def _banca(cursor, sid, foaie, nume):
    """The bank of a sheet: by `idbanca`, else by the sheet's name in the subunit, else a new one. The chosen partner and the convention are set on it."""
    id_partener = foaie.get("idpartener")
    if id_partener is not None:
        cursor.execute("SELECT IdPartener FROM Parteneri WHERE IdPartener = %s", (id_partener,))
        if cursor.fetchone() is None:
            raise ImportEroare("Partenerul ales pentru foaia «%s» nu există." % nume)
    conventie = 1 if foaie.get("conventie") is True else 0
    id_banca = foaie.get("idbanca")
    if id_banca is not None:
        cursor.execute("SELECT IdBanca, Banca FROM Burse_Banci WHERE IdBanca = %s AND IdSubunitate = %s", (id_banca, sid))
    else:
        denumire = _text(foaie.get("banca")) or nume
        cursor.execute("SELECT IdBanca, Banca FROM Burse_Banci WHERE IdSubunitate = %s AND Banca = %s ORDER BY IdBanca LIMIT 1", (sid, denumire))
    banca = cursor.fetchone()
    if banca is None:
        if id_banca is not None:
            raise ImportEroare("Banca aleasă pentru foaia «%s» nu există în subunitate." % nume)
        cursor.execute("INSERT INTO Burse_Banci (IdSubunitate, Banca, IdPartener, Conventie) VALUES (%s, %s, %s, %s)", (sid, denumire, id_partener, conventie))
        return cursor.lastrowid, denumire
    if id_partener is not None:
        cursor.execute("UPDATE Burse_Banci SET IdPartener = %s, Conventie = %s WHERE IdBanca = %s", (id_partener, conventie, banca["IdBanca"]))
    else:
        cursor.execute("UPDATE Burse_Banci SET Conventie = %s WHERE IdBanca = %s", (conventie, banca["IdBanca"]))
    return banca["IdBanca"], banca["Banca"]


def _refuza_dublurile_din_stat(cursor, id_luna, randuri, de_sarit, foi):
    """BRS0-02: a child taken over from a scholarship statement is not added again from a file with another amount."""
    cursor.execute("SELECT COUNT(*) AS N FROM information_schema.TABLES WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'BurseStat_Randuri'")
    if not cursor.fetchone()["N"]:
        return
    cursor.execute("SELECT c.CNP, c.NumeCopil FROM Burse_Copii c JOIN BurseStat_Randuri r ON r.IdBursa = c.IdBursa WHERE c.IdLuna = %s", (id_luna,))
    preluati = {(r["CNP"], reguli.nume_normal(r["NumeCopil"])) for r in cursor.fetchall()}
    erori = []
    for index, r in randuri:
        if de_sarit.get(r["amprenta"], 0) > 0:
            de_sarit[r["amprenta"]] -= 1
            continue
        if (r["cnp"], reguli.nume_normal(r["copil"])) in preluati:
            foaie = _text(foi[index].get("foaie")) or ("foaia %d" % (index + 1))
            _eroare(erori, foaie, r["rand"], "Copil", r["copil"], "Are deja în lună o bursă preluată din statul de burse, cu altă sumă sau alt tip.")
    if erori:
        raise ImportEroare("Importul nu s-a făcut: %d rânduri dublează burse preluate din statul de burse." % len(erori), erori=erori)


def importa(cursor, cerere):
    """Checks the rows, then writes them in the caller's transaction. Returns the answer of the route."""
    randuri, zero = verifica(cerere)
    sid, an, luna = cerere["sid"], cerere["an"], cerere["luna"]
    id_luna, luna_noua = _luna(cursor, sid, an, luna)
    cursor.execute("SELECT AmprentaRand, COUNT(*) AS N FROM Burse_Copii WHERE IdLuna = %s AND AmprentaRand IS NOT NULL GROUP BY AmprentaRand", (id_luna,))
    in_luna = Counter({r["AmprentaRand"]: r["N"] for r in cursor.fetchall()})
    in_fisier = Counter(r["amprenta"] for _, r in randuri)
    de_sarit = Counter({a: min(in_luna[a], n) for a, n in in_fisier.items()})   # the first rows of a fingerprint are the ones already there
    _refuza_dublurile_din_stat(cursor, id_luna, randuri, dict(de_sarit), cerere["foi"])
    rezultat = []
    for index, foaie in enumerate(cerere["foi"]):
        nume = _text(foaie.get("foaie")) or ("foaia %d" % (index + 1))
        id_banca, denumire = _banca(cursor, cerere["sid"], foaie, nume)
        noi, deja, total = 0, 0, reguli.CENT * 0
        for i, r in randuri:
            if i != index:
                continue
            if de_sarit[r["amprenta"]] > 0:
                de_sarit[r["amprenta"]] -= 1
                deja += 1
                continue
            cursor.execute("INSERT INTO Burse_Copii (IdLuna, IdBanca, NrCrt, NumeCopil, NumeTitular, ContIBAN, CNP, Suma, Explicatie, AmprentaRand) "
                           "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                           (id_luna, id_banca, _nr_crt(r["nrcrt"]), r["copil"], r["titular"], r["iban"], r["cnp"], r["suma"], r["explicatie"], r["amprenta"]))
            noi += 1
            total += r["suma"]
        rezultat.append({"foaie": nume, "idbanca": id_banca, "banca": denumire, "noi": noi, "deja": deja, "zero": zero[index], "total_noi": float(total)})
    logger.info("[avacont.burse] import: subunitate %s, %s/%s: %s rânduri noi, %s deja existente",
                sid, luna, an, sum(f["noi"] for f in rezultat), sum(f["deja"] for f in rezultat))
    return {"idluna": id_luna, "luna_noua": luna_noua, "an": an, "luna": luna, "foi": rezultat,
            "noi": sum(f["noi"] for f in rezultat), "deja": sum(f["deja"] for f in rezultat), "zero": sum(f["zero"] for f in rezultat)}
