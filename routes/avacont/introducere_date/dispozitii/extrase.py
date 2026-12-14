# routes/avacont/introducere_date/dispozitii/extrase.py
"""
The budget credit orders and the bank statement lines (slice DISP-04, plan section 5).

A line of a credit order has NrDoc «DB<number>». One title of an order = one line; what is saved is only the key (TZ_Disp_Titlu.IDFXE).
A line and an order meet on: the number, the year, the sector+source of the statement's unit (= the order's CCB), and the title in the account (characters
10-11). The import gives a statement the unit of its SOURCE, so it cannot tell two subunits of one source apart: when two orders answer, nothing is linked.
The amount of a line is taken only when exactly one side (debit / credit) holds a positive value; otherwise nothing is linked. Nothing is guessed.

Same date: linked without asking. Another date: offered to the operator («de_confirmat»). No order with that number: offered for adding («fara_dispozitie»).
Anything else is named, with why («nepotrivite»).
"""
from decimal import Decimal

from . import reguli
from .reguli import DispEroare

_SQL_LINII = (
    "SELECT e.IDFXE, e.NrDoc, e.DataDoc, e.suma_debit, e.suma_credit, h.IdUnitate, h.Cont "
    "  FROM FX_Extrase e JOIN FX_Extrase_H h ON h.IDEXH = e.IDFXH "
    " WHERE e.NrDoc REGEXP '^DB[0-9]' AND NOT EXISTS (SELECT 1 FROM TZ_Disp_Titlu t WHERE t.IDFXE = e.IDFXE) "
    " ORDER BY e.DataDoc, e.IDFXE"
)


def _suma_liniei(rand):
    """The amount of a statement line, or None when it is not one positive value on one side."""
    parti = [Decimal(str(v)).quantize(reguli.CENT) for v in (rand["suma_debit"], rand["suma_credit"]) if v]
    parti = [p for p in parti if p]
    return parti[0] if len(parti) == 1 and parti[0] > 0 else None


def _numar(nr_doc) -> str:
    return str(nr_doc or "").strip()[2:].strip()


def _titlu(cont) -> str:
    cont = str(cont or "")
    return cont[9:11] if len(cont) >= 11 else ""


def suma_extras(cursor, idfxe: int):
    """The amount of one statement line (None when it cannot be told)."""
    cursor.execute("SELECT suma_debit, suma_credit FROM FX_Extrase WHERE IDFXE = %s", (idfxe,))
    rand = cursor.fetchone()
    return None if rand is None else _suma_liniei(rand)


def _dispozitii(cursor) -> dict:
    """{(NUMBER, year): [order with its titles]}."""
    cursor.execute("SELECT d.IdDisp, d.IdSubunitate, d.Numar, d.Data, d.CCB, t.IDDispTitlu, t.Titlu, t.Suma, t.IDFXE "
                   "  FROM TZ_Disp_Capitol d LEFT JOIN TZ_Disp_Titlu t ON t.IDDisp = d.IdDisp ORDER BY d.IdDisp, t.IDDispTitlu")
    dupa_id = {}
    for r in cursor.fetchall():
        d = dupa_id.setdefault(int(r["IdDisp"]), {"iddisp": int(r["IdDisp"]), "idsubunitate": int(r["IdSubunitate"]), "numar": r["Numar"],
                                                  "data": r["Data"], "ccb": r["CCB"], "titluri": []})
        if r["IDDispTitlu"] is not None:
            d["titluri"].append({"idtitlu": int(r["IDDispTitlu"]), "titlu": r["Titlu"], "suma": r["Suma"], "idfxe": r["IDFXE"]})
    rezultat = {}
    for d in dupa_id.values():
        rezultat.setdefault((d["numar"].strip().upper(), d["data"].year), []).append(d)
    return rezultat


def analizeaza(cursor, aplica: bool, numai_disp=None) -> dict:
    """
    Sorts every unlinked «DB» line. With `aplica` the lines that fit exactly (same date included) are linked; `numai_disp` limits the linking to one
    order (after it was saved). `cursor` is a dictionary cursor; with `aplica`, inside a transaction.
    """
    subs = reguli.subunitati(cursor)
    dupa_unitate = {int(s["IdUnitateAccess"]): s for s in subs.values() if s["IdUnitateAccess"] is not None}
    ordine = _dispozitii(cursor)
    cursor.execute(_SQL_LINII)
    randuri = cursor.fetchall()

    legate, de_confirmat, nepotrivite, fara = [], [], [], {}
    potriviri = []
    for r in randuri:
        linie = {"idfxe": int(r["IDFXE"]), "nrdoc": r["NrDoc"], "numar": _numar(r["NrDoc"]), "data": reguli.iso(r["DataDoc"]),
                 "titlu": _titlu(r["Cont"]), "cont": r["Cont"] or ""}
        valoare = _suma_liniei(r)
        linie["suma"] = None if valoare is None else float(valoare)
        eticheta = "Linia %s din %s, titlul %s" % (r["NrDoc"], reguli.data_ro(r["DataDoc"]), linie["titlu"] or "?")
        sub = dupa_unitate.get(int(r["IdUnitate"])) if r["IdUnitate"] is not None else None
        if sub is None or r["DataDoc"] is None:
            nepotrivite.append(dict(linie, mesaj="%s: extrasul nu are unitate cunoscută sau dată." % eticheta))
            continue
        linie["idsubunitate"], linie["ccb"] = int(sub["IdSubunitate"]), sub["SursaSector"]
        candidate = [d for d in ordine.get((linie["numar"].upper(), r["DataDoc"].year), []) if d["ccb"] == sub["SursaSector"]]
        if not candidate:
            cheie = (linie["numar"].upper(), r["DataDoc"].year, linie["ccb"], linie["idsubunitate"])
            grup = fara.setdefault(cheie, {"numar": linie["numar"], "data": linie["data"], "ccb": linie["ccb"],
                                           "idsubunitate": linie["idsubunitate"], "titluri": []})
            grup["titluri"].append({"titlu": linie["titlu"], "suma": linie["suma"], "idfxe": linie["idfxe"]})
            continue
        if len(candidate) > 1:
            nepotrivite.append(dict(linie, mesaj="%s: sunt %s dispoziții cu acest număr." % (eticheta, len(candidate))))
            continue
        disp = candidate[0]
        linie["iddisp"] = disp["iddisp"]
        titluri = [t for t in disp["titluri"] if t["titlu"] == linie["titlu"]]
        if len(titluri) != 1:
            mesaj = "titlul lipsește din dispoziție" if not titluri else "titlul apare de mai multe ori în dispoziție"
            nepotrivite.append(dict(linie, mesaj="%s: %s." % (eticheta, mesaj)))
            continue
        titlu = titluri[0]
        linie["idtitlu"] = titlu["idtitlu"]
        if titlu["idfxe"] is not None:
            nepotrivite.append(dict(linie, mesaj="%s: titlul are deja o linie legată." % eticheta))
        elif valoare is None:
            nepotrivite.append(dict(linie, mesaj="%s: suma liniei nu este pe o singură parte (debit sau credit)." % eticheta))
        elif valoare != titlu["suma"]:
            nepotrivite.append(dict(linie, mesaj="%s: în extras %s lei, în dispoziție %s lei."
                                    % (eticheta, reguli.lei(valoare), reguli.lei(titlu["suma"]))))
        else:
            potriviri.append((linie, disp, r["DataDoc"], eticheta))

    pe_titlu = {}
    for linie, _disp, _data, _eticheta in potriviri:
        pe_titlu[linie["idtitlu"]] = pe_titlu.get(linie["idtitlu"], 0) + 1
    for linie, disp, data_extras, eticheta in potriviri:
        if pe_titlu[linie["idtitlu"]] > 1:
            nepotrivite.append(dict(linie, mesaj="%s: două linii de extras se potrivesc pe același titlu." % eticheta))
        elif disp["data"] != data_extras:
            de_confirmat.append(dict(linie, datadisp=reguli.iso(disp["data"]),
                                     mesaj="Dispoziția %s are data %s, iar în extras este %s."
                                     % (disp["numar"], reguli.data_ro(disp["data"]), reguli.data_ro(data_extras))))
        elif aplica and (numai_disp is None or disp["iddisp"] == numai_disp):
            cursor.execute("UPDATE TZ_Disp_Titlu SET IDFXE = %s WHERE IDDispTitlu = %s AND IDFXE IS NULL", (linie["idfxe"], linie["idtitlu"]))
            legate.append(linie)

    return {"legate": legate, "de_confirmat": de_confirmat, "nepotrivite": nepotrivite, "fara_dispozitie": list(fara.values())}


def leaga(cursor, idtitlu: int, idfxe: int):
    """Links one line the operator confirmed. Everything must fit except the date."""
    cursor.execute("SELECT d.Numar, d.Data, d.CCB, t.Titlu, t.Suma, t.IDFXE FROM TZ_Disp_Titlu t JOIN TZ_Disp_Capitol d ON d.IdDisp = t.IDDisp "
                   "WHERE t.IDDispTitlu = %s FOR UPDATE", (idtitlu,))
    titlu = cursor.fetchone()
    if titlu is None:
        raise DispEroare("Titlul nu mai există în dispoziție.", 404)
    if titlu["IDFXE"] is not None:
        raise DispEroare("Titlul are deja o linie de extras legată.", 409)
    cursor.execute("SELECT e.NrDoc, e.DataDoc, e.suma_debit, e.suma_credit, h.IdUnitate, h.Cont "
                   "  FROM FX_Extrase e JOIN FX_Extrase_H h ON h.IDEXH = e.IDFXH WHERE e.IDFXE = %s FOR UPDATE", (idfxe,))
    linie = cursor.fetchone()
    if linie is None:
        raise DispEroare("Linia de extras nu mai există.", 404)
    cursor.execute("SELECT SursaSector FROM TZ_Subunitati WHERE IdUnitateAccess = %s", (linie["IdUnitate"],))
    unitate = cursor.fetchone()
    cursor.execute("SELECT 1 AS E FROM TZ_Disp_Titlu WHERE IDFXE = %s", (idfxe,))
    if cursor.fetchone() is not None:
        raise DispEroare("Linia de extras este deja legată.", 409)
    nr_doc = str(linie["NrDoc"] or "").strip()
    if (nr_doc[:2].upper() != "DB" or _numar(nr_doc).upper() != titlu["Numar"].strip().upper()
            or linie["DataDoc"] is None or linie["DataDoc"].year != titlu["Data"].year
            or unitate is None or unitate["SursaSector"] != titlu["CCB"] or _titlu(linie["Cont"]) != titlu["Titlu"]):
        raise DispEroare("Linia de extras nu este a acestui titlu (număr, an, sursă sau titlu diferite).", 409)
    valoare = _suma_liniei(linie)
    if valoare is None or valoare != titlu["Suma"]:
        raise DispEroare("Suma din extras (%s) diferă de suma titlului (%s)."
                         % ("neclară" if valoare is None else reguli.lei(valoare), reguli.lei(titlu["Suma"])), 409)
    cursor.execute("UPDATE TZ_Disp_Titlu SET IDFXE = %s WHERE IDDispTitlu = %s", (idfxe, idtitlu))


def dezleaga(cursor, idtitlu: int):
    cursor.execute("SELECT IDFXE FROM TZ_Disp_Titlu WHERE IDDispTitlu = %s FOR UPDATE", (idtitlu,))
    if cursor.fetchone() is None:
        raise DispEroare("Titlul nu mai există în dispoziție.", 404)
    cursor.execute("UPDATE TZ_Disp_Titlu SET IDFXE = NULL WHERE IDDispTitlu = %s", (idtitlu,))
