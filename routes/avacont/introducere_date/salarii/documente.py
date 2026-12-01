# routes/avacont/introducere_date/salarii/documente.py
"""
The accounting documents of a pay roll (slice AV03-06, part 2; the Access form Salarii2019 with tmp_CSAV_Sal_nou / tmp_CSAV_Sal, SalariiSavDoc2019 and the
queries ~SQL 20001-20008). One kind at a time (ANG / VA / PC / PN):

- what is left to book: every row of the stat with an amount, minus what the documents of the pay roll of that kind already hold on it (PC and PN also need an
  amount other than zero);
- a new document: one operation for each chosen row, with the accounts and partners of the row;
- changing a saved document, in place (operator, 30.11.2026): its header, the amounts of its operations, an operation given up (deleted) and a row left to
  book added as a new operation;
- deleting an operation or a document of the pay roll.

Differences from Access decided by the operator (30.11.2026): the explanation of an operation is kept whole (Access cut it at 50 characters); the commitment and
ordonantare numbers stay empty; deleting follows the K-BOT rules (closed period, paid, ordonantare, order of payment) and the note stays when it is left empty.
There is no 8067 / «Data FX» part and no limit of documents.

Everything that writes runs inside the caller's transaction (NoteC.salvare).
"""
from datetime import date
from decimal import Decimal, InvalidOperation

from ..operatii import NoteC
from .stat_incarcare import antet_salvat
from .stat_model import ANG, PC, PN, TIP_DIN_FEL, VA, ZERO, StatEroare, bani

FELURI = (ANG, VA, PC, PN)
TIP_OPERATIE = "10"          # Access Oper.Tip of the salary operations
CONT_TREZORERIE = "770"      # a PN row that takes the money out of the treasury is ordered (Access ~SQL PN_Nou)

MESAJ_AN_ANTERIOR = ("Statul face parte din anul anterior! Nu se pot adăuga documente decât pentru plăți (Card sau Numerar)!")
MESAJ_INCOMPLET = "Nu ai completat toate informațiile!"
MESAJ_NIMIC = "Nu există înregistrări cărora le poți genera operații contabile!"
MESAJ_SCHIMBAT = "Sumele rămase de înregistrat s-au schimbat între timp. Reîncărcați statul. Nu s-a salvat nimic."
MESAJ_DOCUMENT_SCHIMBAT = "Documentul s-a schimbat între timp. Reîncărcați statul. Nu s-a salvat nimic."


def _coloana(fel):
    """The column of TZ_Oper that ties an operation to its row of the stat."""
    return "IdSalarii" if fel == ANG else "IdSalariiLinie"


_SQL_CONTURI = ("pd.SimbolCont AS SimbolDebit, pd.Denumire AS NumeDebit, qd.CodPartener AS CodDebit, qd.DenumirePartener AS PartenerDebit, "
                "pc.SimbolCont AS SimbolCredit, pc.Denumire AS NumeCredit, pc.Cont AS BazaCredit, qc.CodPartener AS CodCredit, "
                "qc.DenumirePartener AS PartenerCredit")


def _randuri_stat(cursor, id_stat, fel):
    """{id of the row: the row} of one kind of the pay roll, in the order of the window."""
    comun = ("r.Explicatie, r.Suma, r.IdContDebit, r.IdPartDebit, r.IdContCredit, r.IdPartCredit, " + _SQL_CONTURI)
    conturi = ("JOIN TZ_PlanCont pd ON pd.IdCont = r.IdContDebit JOIN TZ_PlanCont pc ON pc.IdCont = r.IdContCredit "
               "LEFT JOIN Parteneri qd ON qd.IdPartener = r.IdPartDebit LEFT JOIN Parteneri qc ON qc.IdPartener = r.IdPartCredit ")
    if fel == ANG:
        cursor.execute("SELECT r.IdSalarii AS Id, r.IdClsf, c.Clsf, " + comun + " FROM TZ_Salarii_Stat r JOIN Clasificatii c ON c.IDClsf = r.IdClsf "
                       + conturi + "WHERE r.IdSalariiH = %s ORDER BY c.Clsf, r.IdSalarii", (id_stat,))
    else:
        cursor.execute("SELECT r.IdSalariiLinie AS Id, a.IdClsf, c.Clsf, " + comun + " FROM TZ_Salarii_Stat_Linii r "
                       "JOIN TZ_Salarii_Stat a ON a.IdSalarii = r.IdSalarii JOIN Clasificatii c ON c.IDClsf = a.IdClsf " + conturi
                       + "WHERE a.IdSalariiH = %s AND r.Fel = %s ORDER BY c.Clsf, r.Ordine, r.IdSalariiLinie", (id_stat, TIP_DIN_FEL[fel]))
    return {r["Id"]: r for r in cursor.fetchall()}


def _inregistrat(cursor, id_stat, fel):
    """{id of the row: what the documents of the pay roll of this kind hold on it}."""
    coloana = _coloana(fel)
    cursor.execute("SELECT o." + coloana + " AS Id, SUM(x.Suma) AS Suma FROM TZ_Oper o JOIN TZ_Documente d ON d.IdDocument = o.IdDocument "
                   "JOIN TZ_Debit x ON x.IdOper = o.IdOper WHERE d.IdSalariiH = %s AND d.Fel = %s GROUP BY o." + coloana, (id_stat, fel))
    return {r["Id"]: r["Suma"] or ZERO for r in cursor.fetchall() if r["Id"] is not None}


def _de_inregistrat(randuri, inregistrat, fel):
    """[(row, booked, left)] of what a new document can take."""
    rezultat = []
    for id_rand, r in randuri.items():
        if r["Suma"] is None or (fel in (PC, PN) and r["Suma"] == 0):
            continue
        deja = inregistrat.get(id_rand, ZERO)
        if r["Suma"] - deja != 0:
            rezultat.append((r, deja, r["Suma"] - deja))
    return rezultat


def _conturi_json(r):
    return {"contdebit": r["SimbolDebit"] or "", "contdebitden": r["NumeDebit"] or "", "partdebit": r["CodDebit"] or "",
            "partdebitden": r["PartenerDebit"] or "", "contcredit": r["SimbolCredit"] or "", "contcreditden": r["NumeCredit"] or "",
            "partcredit": r["CodCredit"] or "", "partcreditden": r["PartenerCredit"] or ""}


def _operatii_documente(cursor, id_stat, fel):
    """The operations of the documents; of an operation with more lines on a side the first one is shown, with how many more there are."""
    cursor.execute(
        "SELECT o.IdOper, o.IdDocument, o.IdSalarii, o.IdSalariiLinie, o.IdJurnal, o.Compartiment, o.Explicatie, c.Clsf, "
        "(SELECT SUM(x.Suma) FROM TZ_Debit x WHERE x.IdOper = o.IdOper) AS Curent, "
        "(SELECT COUNT(*) FROM TZ_Debit x WHERE x.IdOper = o.IdOper) AS LiniiDebit, "
        "(SELECT COUNT(*) FROM TZ_Credit x WHERE x.IdOper = o.IdOper) AS LiniiCredit, " + _SQL_CONTURI + " "
        "FROM TZ_Oper o JOIN TZ_Documente d ON d.IdDocument = o.IdDocument LEFT JOIN Clasificatii c ON c.IDClsf = o.IdClsf "
        "LEFT JOIN TZ_Debit dl ON dl.IdLinie = (SELECT MIN(x.IdLinie) FROM TZ_Debit x WHERE x.IdOper = o.IdOper) "
        "LEFT JOIN TZ_PlanCont pd ON pd.IdCont = dl.IdCont LEFT JOIN Parteneri qd ON qd.IdPartener = dl.IdPartener "
        "LEFT JOIN TZ_Credit cl ON cl.IdLinie = (SELECT MIN(x.IdLinie) FROM TZ_Credit x WHERE x.IdOper = o.IdOper) "
        "LEFT JOIN TZ_PlanCont pc ON pc.IdCont = cl.IdCont LEFT JOIN Parteneri qc ON qc.IdPartener = cl.IdPartener "
        "WHERE d.IdSalariiH = %s AND d.Fel = %s ORDER BY c.Clsf, o.IdOper", (id_stat, fel))
    return cursor.fetchall()


def lista(cursor, id_stat, fel, an):
    """What the window shows for one kind of a pay roll. `an` = the work year."""
    antet = antet_salvat(cursor, id_stat)
    randuri = _randuri_stat(cursor, id_stat, fel)
    coloana = _coloana(fel)
    inregistrat = _inregistrat(cursor, id_stat, fel)
    operatii, prima = {}, {}
    for o in _operatii_documente(cursor, id_stat, fel):
        rand = randuri.get(o[coloana])
        curent = o["Curent"] or ZERO
        linie = dict({"idoper": o["IdOper"], "idrand": o[coloana], "clasificatie": o["Clsf"] or "", "explicatie": o["Explicatie"] or "",
                      "stat": float(rand["Suma"]) if rand and rand["Suma"] is not None else None,
                      "altedoc": float(inregistrat.get(o[coloana], curent) - curent), "curent": float(curent)}, **_conturi_json(o))
        # The journal and the department of a document, as its window shows them: those of its first operation.
        if o["IdDocument"] not in prima or o["IdOper"] < prima[o["IdDocument"]]["IdOper"]:
            prima[o["IdDocument"]] = o
        for cheie, numar in (("contdebit", o["LiniiDebit"]), ("contcredit", o["LiniiCredit"])):
            if numar > 1:
                linie[cheie] = "%s (+%d)" % (linie[cheie], numar - 1)
        operatii.setdefault(o["IdDocument"], []).append(linie)
    cursor.execute("SELECT d.IdDocument, d.IdNota, d.NumarDocument, d.DataDocument, d.FelDocument, n.NumarNC, n.An FROM TZ_Documente d "
                   "JOIN TZ_NoteC n ON n.IdNota = d.IdNota WHERE d.IdSalariiH = %s AND d.Fel = %s "
                   "ORDER BY d.NumarDocument, d.DataDocument, d.IdDocument", (id_stat, fel))
    documente = [{"iddocument": d["IdDocument"], "idnota": d["IdNota"], "numarnc": d["NumarNC"], "an": d["An"], "numar": d["NumarDocument"],
                  "data": d["DataDocument"].isoformat(), "feldocument": d["FelDocument"],
                  "idjurnal": prima.get(d["IdDocument"], {}).get("IdJurnal"),
                  "compartiment": prima.get(d["IdDocument"], {}).get("Compartiment") or "", "operatii": operatii.get(d["IdDocument"], [])}
                 for d in cursor.fetchall()]
    nou = [dict({"id": r["Id"], "clasificatie": "" if fel == VA else r["Clsf"], "explicatie": r["Explicatie"], "stat": float(r["Suma"]),
                 "altedoc": float(deja), "rest": float(rest)}, **_conturi_json(r))
           for r, deja, rest in _de_inregistrat(randuri, inregistrat, fel)]
    cursor.execute("SELECT IdNota, NumarNC FROM TZ_NoteC WHERE IdSubunitate = %s AND An = %s ORDER BY NumarNC DESC", (antet.id_subunitate, an))
    note = [{"idnota": n["IdNota"], "numar": n["NumarNC"]} for n in cursor.fetchall()]
    cursor.execute("SELECT IdJurnal, Cod, Denumire FROM TZ_Jurnale ORDER BY Cod")
    jurnale = [{"id": j["IdJurnal"], "cod": j["Cod"], "denumire": j["Denumire"] or ""} for j in cursor.fetchall()]
    cursor.execute("SELECT DISTINCT TRIM(o.Compartiment) AS Valoare FROM TZ_Oper o JOIN TZ_Documente d ON d.IdDocument = o.IdDocument "
                   "JOIN TZ_NoteC n ON n.IdNota = d.IdNota WHERE n.IdSubunitate = %s AND TRIM(o.Compartiment) <> '' ORDER BY Valoare",
                   (antet.id_subunitate,))
    return {"idsalariih": id_stat, "fel": fel, "zecimale": antet.zecimale,
            "refuznou": MESAJ_AN_ANTERIOR if antet.an < an and fel not in (PC, PN) else None,
            "nou": nou, "documente": documente, "note": note, "jurnale": jurnale, "compartimente": [c["Valoare"] for c in cursor.fetchall()]}


# ---------------------------------------------------------------------------------------------
# a new document
# ---------------------------------------------------------------------------------------------
def _text(corp, cheie, lungime):
    valoare = str(corp.get(cheie) or "").strip()
    if not valoare:
        raise StatEroare(MESAJ_INCOMPLET, "INCOMPLET", 400)
    if len(valoare) > lungime:
        raise StatEroare("Câmpul «%s» are cel mult %d de caractere." % (cheie, lungime), "CAMP", 400)
    return valoare


def _intreg_optional(corp, cheie):
    valoare = corp.get(cheie)
    if valoare is None:
        return None
    if type(valoare) is not int or not 0 < valoare <= 2147483647:
        raise StatEroare("Câmpul «%s» nu este valid." % cheie, "CAMP", 400)
    return valoare


def _alese(corp, zecimale, cere_randuri=True):
    """{id of the row: (what the window saw as left, the amount to book)}; a row with no amount is not booked."""
    randuri = corp.get("randuri")
    if not isinstance(randuri, list):
        raise StatEroare("Lista de rânduri lipsește.", "CERERE", 400)
    alese = {}
    pas = Decimal(1).scaleb(-zecimale)
    for r in randuri:
        if not isinstance(r, dict) or type(r.get("id")) is not int or r["id"] in alese:
            raise StatEroare("Un rând nu este valid sau apare de două ori.", "CERERE", 400)
        try:
            rest, suma = Decimal(str(r.get("rest"))), Decimal(str(r.get("suma")))
            if not rest.is_finite() or not suma.is_finite() or abs(suma) >= Decimal("10000000000000000") or suma != suma.quantize(pas):
                raise InvalidOperation
        except (InvalidOperation, ValueError) as err:
            raise StatEroare("O sumă nu este validă (statul are %d zecimale)." % zecimale, "SUMA", 400) from err
        if suma != 0:
            alese[r["id"]] = (rest, suma)
    if not alese and cere_randuri:
        raise StatEroare(MESAJ_NIMIC, "NIMIC", 400)
    return alese


def _verifica_conturi(cursor, id_subunitate, randuri):
    """Access messages 80: every account of the chosen rows must be usable; all the missing ones are named at once."""
    ids = sorted({c for r in randuri for c in (r["IdContDebit"], r["IdContCredit"])})
    cursor.execute("SELECT p.IdCont FROM TZ_PlanCont p JOIN TZ_Subunitati s ON s.SursaSector = p.SursaSector WHERE s.IdSubunitate = %s "
                   "AND p.Activ = 1 AND p.IdCont IN (" + ", ".join(["%s"] * len(ids)) + ")", [id_subunitate] + ids)
    bune = {r["IdCont"] for r in cursor.fetchall()}
    rele = sorted({r[simbol] for r in randuri for cont, simbol in (("IdContDebit", "SimbolDebit"), ("IdContCredit", "SimbolCredit"))
                   if r[cont] not in bune})
    if rele:
        raise StatEroare("Următoarele conturi nu sunt active în planul de conturi al subunității:\n%s\nNu s-a salvat nimic." % "\n".join(rele),
                         "CONT_LIPSA")


def _antet_cerut(corp):
    """The header of a document as asked: all of it is required. The note is an existing one (idnota) or a number."""
    numar = _text(corp, "numar", 100)
    fel_document = _text(corp, "feldocument", 100)
    compartiment = _text(corp, "compartiment", 50)
    id_jurnal = _intreg_optional(corp, "idjurnal")
    id_nota, numar_nota = _intreg_optional(corp, "idnota"), _intreg_optional(corp, "numarnc")
    try:
        data = date.fromisoformat(corp.get("data"))
    except (TypeError, ValueError):
        raise StatEroare(MESAJ_INCOMPLET, "INCOMPLET", 400) from None
    if id_jurnal is None or (id_nota is None and numar_nota is None):
        raise StatEroare(MESAJ_INCOMPLET, "INCOMPLET", 400)
    if numar.upper().startswith("CCV"):
        raise StatEroare("Documentele de închidere au un flux propriu.", "CAMP", 400)
    return {"numar": numar, "feldocument": fel_document, "compartiment": compartiment, "idjurnal": id_jurnal, "idnota": id_nota,
            "numarnc": numar_nota, "data": data}


def _verifica_jurnal(cursor, id_jurnal):
    cursor.execute("SELECT IdJurnal FROM TZ_Jurnale WHERE IdJurnal = %s", (id_jurnal,))
    if not cursor.fetchall():
        raise StatEroare("Jurnalul ales nu mai există.", "CAMP", 400)


def _creeaza_operatiile(cursor, user, sid, an, id_document, fel, cerut, randuri):
    """One operation for each (row of the stat, amount), with the accounts and partners of the row."""
    for r, suma in randuri:
        ordonantare = fel == PC or (fel == PN and str(r["BazaCredit"]).startswith(CONT_TREZORERIE))
        operatie = {"IdJurnal": cerut["idjurnal"], "IdClsf": None if fel == VA else r["IdClsf"], "DataOperatie": cerut["data"],
                    "Explicatie": r["Explicatie"], "Tip": TIP_OPERATIE, "Compartiment": cerut["compartiment"], "Cfpp": True, "Angajament": fel == ANG,
                    "Propunere": fel == ANG, "Ordonantare": ordonantare, "Chelt": False, "Auto": True}
        id_oper = NoteC.creeaza_operatie(cursor, sid, an, id_document, operatie, [(r["IdContDebit"], r["IdPartDebit"], suma)],
                                         [(r["IdContCredit"], r["IdPartCredit"], suma)], user)
        cursor.execute("UPDATE TZ_Oper SET Fel = %s, Platit = 1, " + _coloana(fel) + " = %s WHERE IdOper = %s", (fel, r["Id"], id_oper))


def _libere(cursor, id_stat, fel, alese):
    """The chosen rows with their amounts, in the order of the window; refused when what is left of one changed meanwhile."""
    libere = {r["Id"]: (r, rest) for r, _, rest in _de_inregistrat(_randuri_stat(cursor, id_stat, fel), _inregistrat(cursor, id_stat, fel), fel)}
    if any(i not in libere or libere[i][1] != rest for i, (rest, _) in alese.items()):
        raise StatEroare(MESAJ_SCHIMBAT, "SCHIMBAT")
    return [(r, alese[i][1]) for i, (r, _) in libere.items() if i in alese]


def adauga(cursor, user, id_stat, fel, an, corp):
    antet = antet_salvat(cursor, id_stat, blocheaza=True)
    if antet.an < an and fel not in (PC, PN):
        raise StatEroare(MESAJ_AN_ANTERIOR, "AN_ANTERIOR")
    cerut = _antet_cerut(corp)
    sid = antet.id_subunitate
    NoteC.verifica_data_document(cerut["data"], an, NoteC.data_ultimei_inchideri(cursor, sid, an), "Data documentului", "data")
    _verifica_jurnal(cursor, cerut["idjurnal"])

    randuri = _libere(cursor, id_stat, fel, _alese(corp, antet.zecimale))
    _verifica_conturi(cursor, sid, [r for r, _ in randuri])

    id_nota, numar_nota = NoteC.rezolva_nota(cursor, sid, an, user, cerut["numarnc"], cerut["idnota"], None)
    id_document = NoteC.creeaza_document(cursor, id_nota, cerut["numar"], cerut["data"], cerut["feldocument"], fel, True, user)
    cursor.execute("UPDATE TZ_Documente SET IdSalariiH = %s, Platit = 1 WHERE IdDocument = %s", (id_stat, id_document))
    _creeaza_operatiile(cursor, user, sid, an, id_document, fel, cerut, randuri)
    return {"idsalariih": id_stat, "iddocument": id_document, "numarnc": numar_nota,
            "total": bani(sum((s for _, s in randuri), ZERO))}


# ---------------------------------------------------------------------------------------------
# changing a saved document
# ---------------------------------------------------------------------------------------------
def _sume_cerute(corp, operatii, zecimale):
    """{IdOper: the amount asked}. Every operation of the document must be in the request, with the amount the window saw; 0 = the operation is given up."""
    lista_ceruta = corp.get("operatii")
    if not isinstance(lista_ceruta, list):
        raise StatEroare("Lista de operații lipsește.", "CERERE", 400)
    sume = {}
    pas = Decimal(1).scaleb(-zecimale)
    for r in lista_ceruta:
        if not isinstance(r, dict) or type(r.get("idoper")) is not int or r["idoper"] in sume:
            raise StatEroare("O operație nu este validă sau apare de două ori.", "CERERE", 400)
        try:
            vechi, suma = Decimal(str(r.get("vechi"))), Decimal(str(r.get("suma")))
            if not vechi.is_finite() or not suma.is_finite() or abs(suma) >= Decimal("10000000000000000"):
                raise InvalidOperation
            # An amount left as it was is not judged by the decimals of the stat.
            if suma != vechi and suma != suma.quantize(pas):
                raise InvalidOperation
        except (InvalidOperation, ValueError) as err:
            raise StatEroare("O sumă nu este validă (statul are %d zecimale)." % zecimale, "SUMA", 400) from err
        if r["idoper"] not in operatii or (operatii[r["idoper"]]["Suma"] or ZERO) != vechi:
            raise StatEroare(MESAJ_DOCUMENT_SCHIMBAT, "SCHIMBAT")
        sume[r["idoper"]] = suma
    if set(sume) != set(operatii):
        raise StatEroare(MESAJ_DOCUMENT_SCHIMBAT, "SCHIMBAT")
    return sume


def modifica(cursor, user, id_document, an, corp):
    """Changes a saved document in place. The operations keep their numbers; an operation not touched stays as it is."""
    cursor.execute("SELECT IdSalariiH FROM TZ_Documente WHERE IdDocument = %s", (id_document,))
    rand = cursor.fetchone()
    if rand is None or rand["IdSalariiH"] is None:
        raise StatEroare("Documentul nu mai există sau nu este al unui stat de salarii. Reîncărcați.", "DOCUMENT_LIPSA", 404)
    id_stat = rand["IdSalariiH"]
    antet = antet_salvat(cursor, id_stat, blocheaza=True)
    sid = antet.id_subunitate
    cursor.execute("SELECT d.IdNota, d.NumarDocument, d.DataDocument, d.FelDocument, d.Fel, n.NumarNC, n.An FROM TZ_Documente d "
                   "JOIN TZ_NoteC n ON n.IdNota = d.IdNota WHERE d.IdDocument = %s FOR UPDATE", (id_document,))
    document = cursor.fetchone()
    if document is None or document["Fel"] not in FELURI:
        raise StatEroare("Documentul nu mai există sau nu are felul unui document de salarii. Reîncărcați.", "DOCUMENT_LIPSA", 404)
    if document["An"] != an:
        raise StatEroare("Documentul este din anul %d. Alegeți anul respectiv ca an de lucru." % document["An"], "AN_DOCUMENT")
    fel = document["Fel"]
    cursor.execute("SELECT o.IdOper, o.IdJurnal, o.Compartiment, o.DataOperatie, o.Explicatie, o." + _coloana(fel) + " AS IdRand, "
                   "(SELECT SUM(x.Suma) FROM TZ_Debit x WHERE x.IdOper = o.IdOper) AS Suma FROM TZ_Oper o WHERE o.IdDocument = %s "
                   "ORDER BY o.IdOper FOR UPDATE", (id_document,))
    operatii = {r["IdOper"]: r for r in cursor.fetchall()}
    if not operatii:
        raise StatEroare(MESAJ_DOCUMENT_SCHIMBAT, "SCHIMBAT")

    cerut = _antet_cerut(corp)
    sume = _sume_cerute(corp, operatii, antet.zecimale)
    alese = _alese(corp, antet.zecimale, cere_randuri=False)
    if alese and antet.an < an and fel not in (PC, PN):
        raise StatEroare(MESAJ_AN_ANTERIOR, "AN_ANTERIOR")
    # A row that has an operation in this document is changed through that operation, not added a second time.
    if any(o["IdRand"] in alese for o in operatii.values()):
        raise StatEroare(MESAJ_DOCUMENT_SCHIMBAT, "SCHIMBAT")

    stergeri = [i for i, suma in sume.items() if suma == 0]
    modificari = [(i, suma) for i, suma in sume.items() if suma != 0 and suma != (operatii[i]["Suma"] or ZERO)]
    if len(stergeri) == len(operatii) and not alese:
        raise StatEroare("Documentul ar rămâne fără nicio operație. Folosiți «Șterge document». Nu s-a salvat nimic.", "NIMIC")

    prima = operatii[min(operatii)]
    jurnal_schimbat = cerut["idjurnal"] != prima["IdJurnal"]
    compartiment_schimbat = cerut["compartiment"] != (prima["Compartiment"] or "").strip()
    data_schimbata = cerut["data"] != document["DataDocument"]
    nota_schimbata = (cerut["idnota"] != document["IdNota"] if cerut["idnota"] is not None else cerut["numarnc"] != document["NumarNC"])
    antet_schimbat = (jurnal_schimbat or compartiment_schimbat or data_schimbata or nota_schimbata
                      or cerut["numar"] != (document["NumarDocument"] or "").strip() or cerut["feldocument"] != (document["FelDocument"] or "").strip())
    if not (antet_schimbat or modificari or stergeri or alese):
        return {"idsalariih": id_stat, "iddocument": id_document, "numarnc": document["NumarNC"], "total": bani(sum(sume.values(), ZERO))}

    inchidere = NoteC.data_ultimei_inchideri(cursor, sid, an)
    if NoteC.perioada_inchisa(document["DataDocument"], inchidere):
        raise StatEroare("Documentul face parte dintr-o lună sau dintr-un an închis. Nu s-a salvat nimic.", "OPERATIE_BLOCATA")
    if data_schimbata:
        NoteC.verifica_data_document(cerut["data"], an, inchidere, "Data documentului", "data")
    if jurnal_schimbat:
        _verifica_jurnal(cursor, cerut["idjurnal"])
    # Every operation that is touched must still be free: with a new header, all of them.
    schimbate = dict(modificari)
    for id_oper, o in operatii.items():
        if antet_schimbat or id_oper in schimbate or id_oper in stergeri:
            NoteC.verifica_operatie_salarii(cursor, id_oper, o["Explicatie"] or "Operația", id_oper in schimbate)

    randuri = _libere(cursor, id_stat, fel, alese) if alese else []
    if randuri:
        _verifica_conturi(cursor, sid, [r for r, _ in randuri])

    numar_nota = document["NumarNC"]
    if antet_schimbat:
        id_nota = document["IdNota"]
        if nota_schimbata:
            # The note left empty stays (as at a delete, operator 30.11.2026).
            id_nota, numar_nota = NoteC.rezolva_nota(cursor, sid, an, user, cerut["numarnc"], cerut["idnota"], None)
        cursor.execute("UPDATE TZ_Documente SET IdNota = %s, NumarDocument = %s, DataDocument = %s, FelDocument = %s WHERE IdDocument = %s",
                       (id_nota, cerut["numar"], cerut["data"], cerut["feldocument"], id_document))
        for id_oper, o in operatii.items():
            if jurnal_schimbat:
                cursor.execute("UPDATE TZ_Oper SET IdJurnal = %s WHERE IdOper = %s", (cerut["idjurnal"], id_oper))
            if compartiment_schimbat:
                cursor.execute("UPDATE TZ_Oper SET Compartiment = %s WHERE IdOper = %s", (cerut["compartiment"], id_oper))
            # An operation dated differently from its document keeps its own date.
            if data_schimbata and o["DataOperatie"] == document["DataDocument"]:
                cursor.execute("UPDATE TZ_Oper SET DataOperatie = %s WHERE IdOper = %s", (cerut["data"], id_oper))
    # The new operations first, so that the document is never empty when the given up ones are deleted.
    _creeaza_operatiile(cursor, user, sid, an, id_document, fel, cerut, randuri)
    NoteC.modifica_operatii_salarii(cursor, id_stat, modificari, stergeri)
    total = sum(sume.values(), ZERO) + sum((s for _, s in randuri), ZERO)
    return {"idsalariih": id_stat, "iddocument": id_document, "numarnc": numar_nota, "total": bani(total)}


# ---------------------------------------------------------------------------------------------
# deleting
# ---------------------------------------------------------------------------------------------
def _document_de_salarii(cursor, id_document):
    cursor.execute("SELECT IdSalariiH FROM TZ_Documente WHERE IdDocument = %s FOR UPDATE", (id_document,))
    rand = cursor.fetchone()
    if rand is None or rand["IdSalariiH"] is None:
        raise StatEroare("Documentul nu mai există sau nu este al unui stat de salarii. Reîncărcați.", "DOCUMENT_LIPSA", 404)
    return rand["IdSalariiH"]


def _sterge(cursor, conditie, valoare):
    """Deletes the operations that pass every check (all or none)."""
    from ...modificare_date.operatii import citire
    cursor.execute("SELECT o.IdOper FROM TZ_Oper o WHERE " + conditie + " FOR UPDATE", (valoare,))
    cursor.fetchall()
    randuri = citire.operatii(cursor, conditie, (valoare,))
    for r in randuri:
        motiv = NoteC.motiv_stergere(r, NoteC.data_ultimei_inchideri(cursor, r["IdSubunitate"], r["An"]))
        if motiv is None and (r["IdOP"] is not None or r["FacturiPlatite"]):
            motiv = "Operația selectată este plătită! NU SE POATE ȘTERGE!"
        if motiv:
            if len(randuri) > 1:
                motiv = "Operația «%s» (%s): %s" % (r["Explicatie"] or "", bani(r["SumaDebit"]), motiv)
            raise StatEroare(motiv + " Nu s-a șters nimic.", "OPERATIE_BLOCATA")
    for r in randuri:
        NoteC.sterge_operatie(cursor, r["IdOper"])
    return len(randuri)


def sterge_operatie(cursor, id_oper):
    cursor.execute("SELECT IdDocument FROM TZ_Oper WHERE IdOper = %s", (id_oper,))
    rand = cursor.fetchone()
    if rand is None:
        raise StatEroare("Operația nu mai există. Reîncărcați.", "OPERATIE_LIPSA", 404)
    id_stat = _document_de_salarii(cursor, rand["IdDocument"])
    _sterge(cursor, "o.IdOper = %s", id_oper)
    # As Access: the document goes with its last operation. The note stays.
    NoteC.curata_goale(cursor, rand["IdDocument"], None)
    return {"idsalariih": id_stat, "operatii": 1}


def sterge_document(cursor, id_document):
    id_stat = _document_de_salarii(cursor, id_document)
    numar = _sterge(cursor, "o.IdDocument = %s", id_document)
    NoteC.curata_goale(cursor, id_document, None)
    return {"idsalariih": id_stat, "operatii": numar}
