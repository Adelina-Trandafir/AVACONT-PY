# routes/avacont/introducere_date/dispozitii/salvare.py
"""
The writing of one budget credit order (slice DISP-04), inside the caller's transaction.

Data is never changed by deleting it and creating it again (difference 11): a title or a line that has its key is updated and keeps it (and its link to the
bank statement). As the Access form, a line with no amount is not kept, a title with no line is not kept, and an order with no amount at all is refused.
The title total is the sum of its lines, computed here. A title linked to a statement line must keep exactly that amount (plan section 5).
"""
from decimal import Decimal

from . import extrase, reguli
from .reguli import DispEroare


def citeste_cerere(corp) -> dict:
    """The body checked on its own, before the database is asked anything."""
    if not isinstance(corp, dict):
        raise DispEroare("Corp JSON lipsă sau nevalid.")
    cerere = {
        "iddisp": reguli.intreg(corp.get("iddisp"), "iddisp", False),
        "idsubunitate": reguli.intreg(corp.get("idsubunitate"), "idsubunitate"),
        "numar": reguli.text_scurt(corp.get("numar"), "Numărul"),
        "data": reguli.zi(corp.get("data")),
        "cap": str(corp.get("cap") or "").strip(),
        "titluri": [],
    }
    if not cerere["numar"]:
        raise DispEroare("Completați numărul dispoziției.")
    if not cerere["cap"] or len(cerere["cap"]) > 5:
        raise DispEroare("Alegeți capitolul.")
    titluri = corp.get("titluri")
    if not isinstance(titluri, list):
        raise DispEroare("Lista de titluri lipsește.")
    coduri = set()
    for brut in titluri:
        if not isinstance(brut, dict) or not isinstance(brut.get("linii"), list):
            raise DispEroare("Un titlu are date nevalide.")
        cod = str(brut.get("titlu") or "").strip()
        if not cod or len(cod) > 2:
            raise DispEroare("Un titlu are cod nevalid.")
        if cod in coduri:
            raise DispEroare("Titlul %s apare de două ori în dispoziție." % cod)
        coduri.add(cod)
        titlu = {"idtitlu": reguli.intreg(brut.get("idtitlu"), "idtitlu", False), "titlu": cod,
                 "explicatie": reguli.text_scurt(brut.get("explicatie"), "Explicația titlului %s" % cod), "linii": []}
        for linie in brut["linii"]:
            if not isinstance(linie, dict):
                raise DispEroare("Titlul %s: un rând are date nevalide." % cod)
            titlu["linii"].append({
                "idlinie": reguli.intreg(linie.get("idlinie"), "idlinie", False),
                "idclsf": reguli.intreg(linie.get("idclsf"), "idclsf"),
                "valoare": reguli.suma(linie.get("valoare"), "Titlul %s" % cod),
                "explicatie": reguli.text_scurt(linie.get("explicatie"), "Explicația unui rând")})
        cerere["titluri"].append(titlu)
    if not any(l["valoare"] for t in cerere["titluri"] for l in t["linii"]):
        raise DispEroare("Scrieți cel puțin o sumă pe o clasificație.")
    return cerere


def salveaza(cursor, cerere: dict, utilizator: str) -> int:
    """Writes the order and returns IdDisp. `cursor` is a dictionary cursor inside a transaction."""
    # One save at a time per subunit: the number check below would otherwise let two identical numbers in.
    cursor.execute("SELECT IdSubunitate FROM TZ_Subunitati WHERE IdSubunitate = %s FOR UPDATE", (cerere["idsubunitate"],))
    cursor.fetchall()
    subs = reguli.subunitati(cursor)
    sub = reguli.subunitate(subs, cerere["idsubunitate"])
    iddisp = cerere["iddisp"]
    antet, titluri, linii = _citeste_existent(cursor, iddisp, cerere["idsubunitate"])
    ccb = antet["CCB"] if antet else sub["SursaSector"]

    clasificatii = reguli.clasificatii(cursor, reguli.unitati_clasificatii(subs, sub), ccb)
    cap_neschimbat = antet is not None and antet["Cap"] == cerere["cap"]
    if not cap_neschimbat and cerere["cap"] not in {c["Capitol"] for c in clasificatii.values()}:
        raise DispEroare("Capitolul %s nu are clasificații la această subunitate, pe sursa %s." % (cerere["cap"], ccb))

    _verifica_numar(cursor, cerere, antet)
    nume = reguli.nume_titluri(cursor)
    _verifica_titluri(cerere, titluri, linii, clasificatii, nume, cap_neschimbat)
    _verifica_legate(cursor, cerere, antet, titluri)

    if antet is None:
        cursor.execute("INSERT INTO TZ_Disp_Capitol (IdSubunitate, Numar, Data, Cap, CCB, UN) VALUES (%s, %s, %s, %s, %s, %s)",
                       (cerere["idsubunitate"], cerere["numar"], cerere["data"], cerere["cap"], ccb, utilizator))
        iddisp = int(cursor.lastrowid)
    else:
        cursor.execute("UPDATE TZ_Disp_Capitol SET Numar = %s, Data = %s, Cap = %s WHERE IdDisp = %s",
                       (cerere["numar"], cerere["data"], cerere["cap"], iddisp))
    _scrie_titluri(cursor, iddisp, cerere, titluri, linii, clasificatii, nume)
    return iddisp


def sterge(cursor, iddisp: int):
    """Deletes one order with its titles and lines (difference 1: in order, in one transaction). The statement lines become unlinked."""
    cursor.execute("SELECT IdDisp FROM TZ_Disp_Capitol WHERE IdDisp = %s FOR UPDATE", (iddisp,))
    if cursor.fetchone() is None:
        raise DispEroare("Dispoziția nu mai există.", 404)
    cursor.execute("DELETE a FROM TZ_Disp_Articol a JOIN TZ_Disp_Titlu t ON t.IDDispTitlu = a.IdDispTitlu WHERE t.IDDisp = %s", (iddisp,))
    cursor.execute("DELETE FROM TZ_Disp_Titlu WHERE IDDisp = %s", (iddisp,))
    cursor.execute("DELETE FROM TZ_Disp_Capitol WHERE IdDisp = %s", (iddisp,))


def _citeste_existent(cursor, iddisp, idsubunitate):
    """(header, {IDDispTitlu: title}, {IDDispSub: line}) of the stored order, locked; (None, {}, {}) for a new one."""
    if iddisp is None:
        return None, {}, {}
    cursor.execute("SELECT IdDisp, IdSubunitate, Numar, Data, Cap, CCB FROM TZ_Disp_Capitol WHERE IdDisp = %s FOR UPDATE", (iddisp,))
    antet = cursor.fetchone()
    if antet is None:
        raise DispEroare("Dispoziția nu mai există (a șters-o altcineva).", 404)
    if int(antet["IdSubunitate"]) != idsubunitate:
        raise DispEroare("Dispoziția este a altei subunități.", 409)
    cursor.execute("SELECT IDDispTitlu, Titlu, Explicatie, IDFXE FROM TZ_Disp_Titlu WHERE IDDisp = %s FOR UPDATE", (iddisp,))
    titluri = {int(r["IDDispTitlu"]): r for r in cursor.fetchall()}
    cursor.execute("SELECT a.IDDispSub, a.IdDispTitlu, a.IdClsf, a.Clsf FROM TZ_Disp_Articol a "
                   "JOIN TZ_Disp_Titlu t ON t.IDDispTitlu = a.IdDispTitlu WHERE t.IDDisp = %s FOR UPDATE", (iddisp,))
    linii = {int(r["IDDispSub"]): r for r in cursor.fetchall()}
    return antet, titluri, linii


def _verifica_numar(cursor, cerere, antet):
    """Difference 17: a number is used once per subunit and year. Checked when the order is new or its number / year changes."""
    if antet is not None and antet["Numar"] == cerere["numar"] and antet["Data"].year == cerere["data"].year:
        return
    cursor.execute("SELECT 1 AS E FROM TZ_Disp_Capitol WHERE IdSubunitate = %s AND Numar = %s AND YEAR(Data) = %s AND IdDisp <> %s LIMIT 1",
                   (cerere["idsubunitate"], cerere["numar"], cerere["data"].year, cerere["iddisp"] or 0))
    if cursor.fetchone() is not None:
        raise DispEroare("Numărul %s a mai fost folosit în anul %s la această subunitate." % (cerere["numar"], cerere["data"].year), 409)


def _verifica_titluri(cerere, titluri, linii, clasificatii, nume, cap_neschimbat):
    """Every title and line sent points at something real; what is already stored unchanged is not judged again."""
    for t in cerere["titluri"]:
        vechi = None
        if t["idtitlu"] is not None:
            vechi = titluri.get(t["idtitlu"])
            if vechi is None or vechi["Titlu"] != t["titlu"]:
                raise DispEroare("Titlul %s nu mai este în dispoziție (l-a schimbat altcineva). Reîncărcați dispoziția." % t["titlu"], 409)
        elif t["titlu"] not in nume or t["titlu"] == reguli.TITLU_EXCLUS:
            raise DispEroare("Titlul %s nu este în nomenclatorul de titluri." % t["titlu"])
        for l in t["linii"]:
            stocata = linii.get(l["idlinie"]) if l["idlinie"] is not None else None
            if l["idlinie"] is not None and (stocata is None or int(stocata["IdDispTitlu"]) != t["idtitlu"]):
                raise DispEroare("Titlul %s: un rând nu mai este în dispoziție. Reîncărcați dispoziția." % t["titlu"], 409)
            if not l["valoare"] or (cap_neschimbat and stocata is not None and int(stocata["IdClsf"]) == l["idclsf"]):
                continue
            clsf = clasificatii.get(l["idclsf"])
            if clsf is None or clsf["Capitol"] != cerere["cap"] or clsf["Titlu"] != t["titlu"]:
                raise DispEroare("Titlul %s: o clasificație aleasă nu este a capitolului %s și a titlului." % (t["titlu"], cerere["cap"]))


def _verifica_legate(cursor, cerere, antet, titluri):
    """A title linked to a statement line keeps that line's number and amount; to change them the operator unlinks it first."""
    legate = {i: t for i, t in titluri.items() if t["IDFXE"] is not None}
    if not legate:
        return
    if antet["Numar"] != cerere["numar"]:
        raise DispEroare("Dispoziția are titluri legate de extras: dezlegați-le înainte de a schimba numărul.", 409)
    trimise = {t["idtitlu"]: sum((l["valoare"] for l in t["linii"]), Decimal("0.00")) for t in cerere["titluri"] if t["idtitlu"] is not None}
    for idtitlu, t in legate.items():
        din_extras = extrase.suma_extras(cursor, int(t["IDFXE"]))
        noua = trimise.get(idtitlu, Decimal("0.00"))
        if din_extras is None or noua != din_extras:
            raise DispEroare("Titlul %s este legat de o linie de extras de %s lei; suma pe clasificații este %s lei."
                             % (t["Titlu"], reguli.lei(din_extras or Decimal(0)), reguli.lei(noua)), 409)


def _scrie_titluri(cursor, iddisp, cerere, titluri, linii, clasificatii, nume):
    pastrate = {t["idtitlu"] for t in cerere["titluri"] if t["idtitlu"] is not None and any(l["valoare"] for l in t["linii"])}
    for idtitlu in sorted(set(titluri) - pastrate):
        cursor.execute("DELETE FROM TZ_Disp_Articol WHERE IdDispTitlu = %s", (idtitlu,))
        cursor.execute("DELETE FROM TZ_Disp_Titlu WHERE IDDispTitlu = %s AND IDDisp = %s", (idtitlu, iddisp))
    for t in cerere["titluri"]:
        de_scris = [l for l in t["linii"] if l["valoare"]]
        if not de_scris:
            continue
        total = sum((l["valoare"] for l in de_scris), Decimal("0.00"))
        explicatie = reguli.explicatie_titlu(t["explicatie"], total, nume.get(t["titlu"]))
        idtitlu = t["idtitlu"]
        if idtitlu is None:
            cursor.execute("INSERT INTO TZ_Disp_Titlu (IDDisp, Titlu, Suma, Explicatie) VALUES (%s, %s, %s, %s)", (iddisp, t["titlu"], total, explicatie))
            idtitlu = int(cursor.lastrowid)
        else:
            cursor.execute("UPDATE TZ_Disp_Titlu SET Suma = %s, Explicatie = %s WHERE IDDispTitlu = %s", (total, explicatie, idtitlu))
            trimise = {l["idlinie"] for l in de_scris if l["idlinie"] is not None}
            for idlinie in sorted(i for i, v in linii.items() if int(v["IdDispTitlu"]) == idtitlu and i not in trimise):
                cursor.execute("DELETE FROM TZ_Disp_Articol WHERE IDDispSub = %s", (idlinie,))
        for l in de_scris:
            _scrie_linie(cursor, idtitlu, l, linii, clasificatii)


def _scrie_linie(cursor, idtitlu, linie, linii, clasificatii):
    """One line. The text of the classification (Clsf) is written only when the classification is chosen or changed."""
    stocata = linii.get(linie["idlinie"]) if linie["idlinie"] is not None else None
    if stocata is not None and int(stocata["IdClsf"]) == linie["idclsf"]:
        clsf = stocata["Clsf"]
    else:
        clsf = clasificatii[linie["idclsf"]]["Clsf"]
    valori = (linie["idclsf"], clsf, linie["valoare"], linie["explicatie"] or None)
    if stocata is None:
        cursor.execute("INSERT INTO TZ_Disp_Articol (IdDispTitlu, IdClsf, Clsf, Valoare, Explicatie) VALUES (%s, %s, %s, %s, %s)", (idtitlu,) + valori)
    else:
        cursor.execute("UPDATE TZ_Disp_Articol SET IdClsf = %s, Clsf = %s, Valoare = %s, Explicatie = %s WHERE IDDispSub = %s", valori + (linie["idlinie"],))
