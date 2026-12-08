# routes/avacont/configurari/sablon_salarii/sablon_salarii.py
"""
The salary templates of the unit database (slice AV01-15; tables Sablon_Salarii + Sablon_SalariiLinie; the Access DefaSalarii + VA + PC + PN,
button OCS, form OCS). Named SablonSalarii by the operator. Keys renamed in slice AV03-11 (IDS, IDL, IDLVA).

An ARTICLE (a classification of the pay roll, NN.NN.NN, of one SUBUNIT) has ONE commitment operation (debit / credit base accounts + partners) and lines of
three kinds: RETINERE (kept from the salary; its DEBIT is the CREDIT of the article, save for lines ported from Access with their own), VIRAMENT (the payment of what was kept; it may point at the
RETINERE it pays), NUMERAR (salaries paid in cash). The accounts are BASE accounts (AVACONT_COMUN.DefaCont); the full account is composed when a month is applied.
A side of an article or line has a fixed partner or none (null): a salary template has no «partner of the operation» (decided 25.11.2026).

    GET  /api/avacont/sabloane-salarii
        -> 200 { "articole": [ { "ids", "idsubunitate", "clasificatie", "explicatie", "contdebit", "contcredit", "idpartdebit", "idpartcredit",
                                 "linii": [ { "idl", "tip", "idlva", "explicatie", "contdebit", "contcredit", "idpartdebit", "idpartcredit",
                                              "estecm" } ] } ],
                 "subunitati": [ { "idsubunitate", "capitol", "sursasector", "denumire", "idunitate" } ],
                 "conturi":    [ { "simbol", "denumire" } ],
                 "parteneri":  [ { "idpartener", "cod", "denumire", "idunitate", "sursasector" } ],
                 "clase":         [ { "clasa", "denumire" } ],
                 "clasificatii":  [ { "ss", "articol", "alineat" } ],
                 "nume_clsfe":    [ { "cod", "denumire" } ] }
        Every article of the unit database (the window keeps the ones of the chosen subunit), plus the lists its combos need, the account classes the
        account list is grouped by and the economic classifications of the unit (with their names) the «new article» window offers (AV04-03).

    POST /api/avacont/sabloane-salarii
        { "articole": [ { "ids": n | null, ...article..., "linii": [ { "ref": n, "idl": n | null, "refva": ref | null, ...line... } ] } ], "sterse": [ ids, ... ] }
        -> 200 { "articole": n }.  ONE transaction: the articles in "sterse" are deleted, then every article sent is updated or inserted together with its
        lines (a line with idl is updated, one without is added, an old line that is not sent is deleted). "ref" is a number the window gives every
        line so that a VIRAMENT can name the RETINERE it pays even when that one is not saved yet ("refva" = the ref of that line).
        400 for an invalid article (the message names it), 409 for a line or article that is used and cannot be deleted.

Rules checked here: an article needs at least ONE virament (operator, 23.10.2026); every account exists; a fixed partner exists; no new
medical-leave tick beside another of the same kind (ticks already stored, e.g. ported from Access, stay as they are; AV04-03); the debit (account + partner) of a RETINERE must be the credit of its article, except a difference already stored with that same debit (ported from Access; ME10-01), and the retention a virament points at must be in the same article: otherwise
the save is refused and the line is named (nothing sent by the window is ever changed or dropped); the classification is NN.NN.NN.
"""
import logging
import re

import mysql.connector
from mysql.connector import errorcode
from flask import g, request

from routes.auth.guard import require_session
from utils.current_source import UNITS_SQL
from utils.database import get_kbot_connection
from utils.unitati_proiect import not_project

from ... import avacont_bp
from ...common import json_utf8, rollback

logger = logging.getLogger(__name__)

_CLASIFICATIE = re.compile(r"^[0-9]{2}\.[0-9]{2}\.[0-9]{2}$")
_TIPURI = ("RETINERE", "VIRAMENT", "NUMERAR")


@avacont_bp.route("/api/avacont/sabloane-salarii", methods=["GET"])
@require_session
def get_sabloane_salarii():
    """Every article with its lines, and the lists the window's combos need."""
    db_name = g.session.db_name
    conn = None
    try:
        conn = get_kbot_connection(db_name)
        cursor = conn.cursor()
        cursor.execute("SELECT IDS, IdSubunitate, Clasificatie, Explicatie, ContDebit, ContCredit, IdPartDebit, IdPartCredit "
                       "  FROM Sablon_Salarii ORDER BY IdSubunitate, Clasificatie, IDS")
        articole = {}
        for r in cursor.fetchall():
            articole[int(r[0])] = {
                "ids": int(r[0]), "idsubunitate": int(r[1]), "clasificatie": r[2], "explicatie": r[3] or "",
                "contdebit": int(r[4]), "contcredit": int(r[5]),
                "idpartdebit": int(r[6]) if r[6] is not None else None,
                "idpartcredit": int(r[7]) if r[7] is not None else None, "linii": []}
        cursor.execute("SELECT IDL, IDS, Tip, IDLVA, Explicatie, ContDebit, ContCredit, IdPartDebit, IdPartCredit, EsteCM "
                       "  FROM Sablon_SalariiLinie ORDER BY IDS, Tip, Ordine, IDL")
        for r in cursor.fetchall():
            articol = articole.get(int(r[1]))
            if articol is None:
                continue
            articol["linii"].append({
                "idl": int(r[0]), "tip": r[2], "idlva": int(r[3]) if r[3] is not None else None, "explicatie": r[4] or "",
                "contdebit": int(r[5]), "contcredit": int(r[6]),
                "idpartdebit": int(r[7]) if r[7] is not None else None,
                "idpartcredit": int(r[8]) if r[8] is not None else None, "estecm": bool(r[9])})
        cursor.execute("SELECT IdSubunitate, Capitol, SursaSector, Denumire, IdUnitateAccess FROM TZ_Subunitati ORDER BY Capitol, Denumire")
        subunitati = [{"idsubunitate": int(r[0]), "capitol": r[1], "sursasector": r[2], "denumire": r[3] or "",
                       "idunitate": int(r[4]) if r[4] is not None else None} for r in cursor.fetchall()]
        cursor.execute("SELECT Simbol, DENUMIRE FROM AVACONT_COMUN.DefaCont ORDER BY Simbol")
        conturi = [{"simbol": int(r[0]), "denumire": r[1] or ""} for r in cursor.fetchall()]
        # AV04-02: every partner of every unit. A code is unique only inside its unit, so each one goes with its unit and the unit's sector+source.
        cursor.execute("SELECT p.IdPartener, p.CodPartener, p.DenumirePartener, p.IdUnitate, u.SursaSector "
                       "  FROM Parteneri p LEFT JOIN " + UNITS_SQL + " u ON u.IdUnitate = p.IdUnitate ORDER BY p.CodPartener, p.IdUnitate")
        parteneri = [{"idpartener": int(r[0]), "cod": r[1], "denumire": r[2] or "", "idunitate": int(r[3]), "sursasector": r[4] or ""}
                     for r in cursor.fetchall()]
        cursor.execute("SELECT Clasa, Denumire FROM AVACONT_COMUN.DefaClase ORDER BY Clasa")
        clase = [{"clasa": int(r[0]), "denumire": r[1] or ""} for r in cursor.fetchall()]
        cursor.execute("SELECT DISTINCT SS, Articol, Alineat FROM Clasificatii WHERE " + not_project("Clasificatii.IdUnitate") + " ORDER BY SS, Articol, Alineat")
        clasificatii = [{"ss": r[0], "articol": r[1], "alineat": r[2]} for r in cursor.fetchall()]
        cursor.execute("SELECT ClsfE, Denumire FROM AVACONT_COMUN.DefaClsfE ORDER BY ClsfE")
        nume_clsfe = [{"cod": r[0], "denumire": (r[1] or "").strip()} for r in cursor.fetchall()]
        logger.info("[avacont.sablon_salarii] %s: %s articole", db_name, len(articole))
        return json_utf8({"articole": list(articole.values()), "subunitati": subunitati, "conturi": conturi, "parteneri": parteneri,
                          "clase": clase, "clasificatii": clasificatii, "nume_clsfe": nume_clsfe}, 200)
    except Exception as e:
        logger.error("[avacont.sablon_salarii] citire %s: %s", db_name, e, exc_info=True)
        return json_utf8({"error": f"Eroare la citirea șabloanelor de salarii: {e}"}, 500)
    finally:
        if conn is not None:
            conn.close()


def _intreg(valoare):
    """int(valoare) or None when it is missing; ValueError when it is not a number."""
    if valoare is None or valoare == "":
        return None
    return int(valoare)


def _parte(brut: dict, nume: str, prefix_id: str):
    """(partner id or None, error) of one side. 0 = the window holds a partner code it cannot tie to one partner. `nume` names the row in the message."""
    idp = _intreg(brut.get(prefix_id))
    if idp is not None and idp <= 0:
        return None, f"{nume}: alegeți un partener care există pe sursa capitolului."
    return idp, None


def _valideaza_linie(articol: dict, nr: int, brut):
    """(line, error): one line checked. `nr` is the 1-based position among the lines sent, for the message."""
    nume = f"Articolul {articol['clasificatie']}, linia {nr}"
    if not isinstance(brut, dict):
        return None, f"{nume}: date nevalide."
    tip = str(brut.get("tip") or "").strip().upper()
    if tip not in _TIPURI:
        return None, f"{nume}: felul liniei trebuie să fie reținere, virament sau numerar."
    try:
        ref = _intreg(brut.get("ref"))
        idl = _intreg(brut.get("idl"))
        refva = _intreg(brut.get("refva"))
        cont_debit = _intreg(brut.get("contdebit"))
        cont_credit = _intreg(brut.get("contcredit"))
    except (TypeError, ValueError):
        return None, f"{nume}: număr nevalid."
    explicatie = str(brut.get("explicatie") or "").strip()
    if not explicatie:
        return None, f"{nume}: completați explicația."
    if len(explicatie) > 255:
        return None, f"{nume}: explicația este prea lungă."
    if cont_debit is None or cont_credit is None:
        return None, f"{nume}: alegeți contul debitor și contul creditor."
    try:
        id_d, eroare = _parte(brut, nume, "idpartdebit")
        if eroare:
            return None, eroare
        id_c, eroare = _parte(brut, nume, "idpartcredit")
        if eroare:
            return None, eroare
    except (TypeError, ValueError):
        return None, f"{nume}: număr nevalid."
    cm = bool(brut.get("estecm"))
    if cm and tip == "NUMERAR":
        return None, f"{nume}: «CM» se bifează doar la rețineri și viramente."
    if refva is not None and tip != "VIRAMENT":
        return None, f"{nume}: doar un virament poate plăti o reținere."
    return {"ref": ref, "idl": idl, "refva": refva, "tip": tip, "explicatie": explicatie, "contdebit": cont_debit, "contcredit": cont_credit,
            "idpartdebit": id_d, "idpartcredit": id_c, "estecm": cm}, None


def _verifica_legaturi(nume: str, articol: dict):
    """The message of the first line that breaks a rule between lines, or None: a virament may point only at a retention of the same article.
    The debit of a retention is checked against what is stored (_verifica_debit_retineri)."""
    tipuri = {l["ref"]: l["tip"] for l in articol["linii"]}
    for l in articol["linii"]:
        if l["refva"] is not None and tipuri.get(l["refva"]) != "RETINERE":
            return (f"{nume}: viramentul «{l['explicatie']}» plătește o reținere care nu mai este în articol. "
                    "Nu s-a salvat nimic.")
    return None


def _valideaza_articol(brut, nr: int):
    """(article, error): one article with its lines checked."""
    if not isinstance(brut, dict):
        return None, f"Articolul {nr}: date nevalide."
    clasificatie = str(brut.get("clasificatie") or "").strip()
    if not _CLASIFICATIE.match(clasificatie):
        return None, f"Articolul {nr}: clasificația trebuie să fie de felul 10.01.01."
    nume = f"Articolul {clasificatie}"
    explicatie = str(brut.get("explicatie") or "").strip()
    if not explicatie:
        return None, f"{nume}: completați explicația."
    if len(explicatie) > 255:
        return None, f"{nume}: explicația este prea lungă."
    try:
        ids = _intreg(brut.get("ids"))
        idsub = _intreg(brut.get("idsubunitate"))
        cont_debit = _intreg(brut.get("contdebit"))
        cont_credit = _intreg(brut.get("contcredit"))
    except (TypeError, ValueError):
        return None, f"{nume}: număr nevalid."
    if idsub is None:
        return None, f"{nume}: alegeți capitolul (subunitatea)."
    if cont_debit is None or cont_credit is None:
        return None, f"{nume}: alegeți contul debitor și contul creditor al angajamentului."
    try:
        id_d, eroare = _parte(brut, nume, "idpartdebit")
        if eroare:
            return None, eroare
        id_c, eroare = _parte(brut, nume, "idpartcredit")
        if eroare:
            return None, eroare
    except (TypeError, ValueError):
        return None, f"{nume}: număr nevalid."
    articol = {"ids": ids, "idsubunitate": idsub, "clasificatie": clasificatie, "explicatie": explicatie,
               "contdebit": cont_debit, "contcredit": cont_credit, "idpartdebit": id_d, "idpartcredit": id_c, "linii": []}
    linii_brut = brut.get("linii")
    if not isinstance(linii_brut, list):
        return None, f"{nume}: lista de linii lipsește."
    refuri = set()
    for i, lb in enumerate(linii_brut, start=1):
        linie, eroare = _valideaza_linie(articol, i, lb)
        if eroare:
            return None, eroare
        if linie["ref"] is None or linie["ref"] in refuri:
            return None, f"{nume}, linia {i}: referința liniei lipsește sau se repetă."
        refuri.add(linie["ref"])
        articol["linii"].append(linie)
    # Nothing the window sent is ever changed or dropped here: a line that breaks a rule refuses the whole save, by name (AV01-19).
    eroare = _verifica_legaturi(nume, articol)
    if eroare:
        return None, eroare
    if not any(l["tip"] == "VIRAMENT" for l in articol["linii"]):
        return None, f"{nume}: un articol are nevoie de cel puțin un virament; adăugați unul înainte de salvare."
    return articol, None


def _valideaza(corp: dict):
    """(articole, sterse, error): the body checked; error is the Romanian message of the first problem."""
    articole_brut = corp.get("articole")
    sterse_brut = corp.get("sterse", [])
    if not isinstance(articole_brut, list) or not isinstance(sterse_brut, list):
        return None, None, "Lista de articole lipsește."
    sterse = []
    for s in sterse_brut:
        try:
            sterse.append(int(s))
        except (TypeError, ValueError):
            return None, None, "Un articol de șters nu este valid."
    articole = []
    for i, brut in enumerate(articole_brut, start=1):
        articol, eroare = _valideaza_articol(brut, i)
        if eroare:
            return None, None, eroare
        articole.append(articol)
    return articole, sterse, None


def _verifica_referinte(cursor, articole):
    """The message for the first subunit / account / partner an article points at that does not exist; None when all exist."""
    cursor.execute("SELECT IdSubunitate FROM TZ_Subunitati")
    subunitati = {int(r[0]) for r in cursor.fetchall()}
    cursor.execute("SELECT Simbol FROM AVACONT_COMUN.DefaCont")
    conturi = {int(r[0]) for r in cursor.fetchall()}
    cursor.execute("SELECT IdPartener FROM Parteneri")
    parteneri = {int(r[0]) for r in cursor.fetchall()}
    for a in articole:
        nume = f"Articolul {a['clasificatie']}"
        if a["idsubunitate"] not in subunitati:
            return f"{nume}: capitolul ales nu există."
        for rand in [a] + a["linii"]:
            for cont in (rand["contdebit"], rand["contcredit"]):
                if cont not in conturi:
                    return f"{nume}: contul {cont} nu există în nomenclator."
            for part in (rand["idpartdebit"], rand["idpartcredit"]):
                if part is not None and part not in parteneri:
                    return f"{nume}: un partener fix ales nu mai există."
    return None


def _verifica_cm(cursor, articole):
    """The message of the first article that ticks «CM» on a new line beside another line of the same kind, or None. Several ticks of a kind are accepted
    only when every one of them is already stored (articles ported from Access keep theirs; AV04-03). Run BEFORE anything is written."""
    for a in articole:
        for tip, fel in (("RETINERE", "rețineri"), ("VIRAMENT", "viramente")):
            bifate = [l for l in a["linii"] if l["tip"] == tip and l["estecm"]]
            if len(bifate) < 2:
                continue
            salvate = set()
            if a["ids"] is not None:
                cursor.execute("SELECT IDL FROM Sablon_SalariiLinie WHERE IDS = %s AND Tip = %s AND EsteCM = 1", (a["ids"], tip))
                salvate = {int(r[0]) for r in cursor.fetchall()}
            if any(l["idl"] not in salvate for l in bifate):
                nume = ", ".join(f"«{l['explicatie']}»" for l in bifate)
                return (f"Articolul {a['clasificatie']}: «CM» este bifat la mai multe {fel} ({nume}). "
                        "Se poate bifa o singură linie. Nu s-a salvat nimic.")
    return None


def _verifica_debit_retineri(cursor, articole):
    """The message of the first retention whose debit (account and partner) is not the credit of its article, or None. Such a difference is accepted only
    when it is ALREADY STORED with that same debit: what came from Access stays as it is, a new difference is refused (slice ME10-01). Run BEFORE anything
    is written."""
    for a in articole:
        credit = (a["contcredit"], a["idpartcredit"])
        diferite = [l for l in a["linii"] if l["tip"] == "RETINERE" and (l["contdebit"], l["idpartdebit"]) != credit]
        if not diferite:
            continue
        salvate = {}
        if a["ids"] is not None:
            cursor.execute(
                "SELECT l.IDL, l.ContDebit, l.IdPartDebit FROM Sablon_SalariiLinie l JOIN Sablon_Salarii s ON s.IDS = l.IDS "
                " WHERE l.IDS = %s AND l.Tip = 'RETINERE' AND NOT (l.ContDebit <=> s.ContCredit AND l.IdPartDebit <=> s.IdPartCredit)",
                (a["ids"],))
            salvate = {int(r[0]): (int(r[1]), int(r[2]) if r[2] is not None else None) for r in cursor.fetchall()}
        for l in diferite:
            if l["idl"] is None or salvate.get(l["idl"]) != (l["contdebit"], l["idpartdebit"]):
                return (f"Articolul {a['clasificatie']}: reținerea «{l['explicatie']}» are alt debit (cont sau partener) decât "
                        "creditul articolului. Nu s-a salvat nimic.")
    return None


def _scrie_articol(cursor, a):
    """Writes one article and its lines (inside the caller's transaction); returns None or a (message, status) pair."""
    if a["ids"] is None:
        cursor.execute(
            "INSERT INTO Sablon_Salarii (IdSubunitate, Clasificatie, Explicatie, ContDebit, ContCredit, IdPartDebit, IdPartCredit) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (a["idsubunitate"], a["clasificatie"], a["explicatie"], a["contdebit"], a["contcredit"], a["idpartdebit"], a["idpartcredit"]))
        a["ids"] = int(cursor.lastrowid)
        vechi = set()
    else:
        cursor.execute("SELECT 1 FROM Sablon_Salarii WHERE IDS = %s", (a["ids"],))
        if not cursor.fetchone():
            return f"Articolul {a['clasificatie']} nu mai există (l-a șters altcineva).", 404
        cursor.execute(
            "UPDATE Sablon_Salarii SET IdSubunitate = %s, Clasificatie = %s, Explicatie = %s, ContDebit = %s, ContCredit = %s, "
            "IdPartDebit = %s, IdPartCredit = %s WHERE IDS = %s",
            (a["idsubunitate"], a["clasificatie"], a["explicatie"], a["contdebit"], a["contcredit"], a["idpartdebit"], a["idpartcredit"], a["ids"]))
        cursor.execute("SELECT IDL FROM Sablon_SalariiLinie WHERE IDS = %s", (a["ids"],))
        vechi = {int(r[0]) for r in cursor.fetchall()}
    pastrate = {l["idl"] for l in a["linii"] if l["idl"] is not None}
    for idl in vechi - pastrate:
        try:
            cursor.execute("DELETE FROM Sablon_SalariiLinie WHERE IDL = %s", (idl,))
        except mysql.connector.Error as e:
            if e.errno == errorcode.ER_ROW_IS_REFERENCED_2:
                return f"Articolul {a['clasificatie']}: o linie ștearsă este folosită de operații și nu se poate șterge.", 409
            raise
    ids_linii = {}
    ordine = {}
    for l in a["linii"]:
        ordine[l["tip"]] = ordine.get(l["tip"], 0) + 1
        valori = (l["tip"], ordine[l["tip"]], l["explicatie"], l["contdebit"], l["contcredit"], l["idpartdebit"], l["idpartcredit"],
                  int(l["estecm"]))
        if l["idl"] is not None and l["idl"] in vechi:
            cursor.execute(
                "UPDATE Sablon_SalariiLinie SET Tip = %s, IDLVA = NULL, Ordine = %s, Explicatie = %s, ContDebit = %s, ContCredit = %s, "
                "IdPartDebit = %s, IdPartCredit = %s, EsteCM = %s WHERE IDL = %s AND IDS = %s",
                valori + (l["idl"], a["ids"]))
            ids_linii[l["ref"]] = l["idl"]
        else:
            cursor.execute(
                "INSERT INTO Sablon_SalariiLinie (IDS, Tip, Ordine, Explicatie, ContDebit, ContCredit, IdPartDebit, IdPartCredit, EsteCM) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)", (a["ids"],) + valori)
            ids_linii[l["ref"]] = int(cursor.lastrowid)
    for l in a["linii"]:
        if l["refva"] is not None and l["refva"] in ids_linii:
            cursor.execute("UPDATE Sablon_SalariiLinie SET IDLVA = %s WHERE IDL = %s", (ids_linii[l["refva"]], ids_linii[l["ref"]]))
    return None


@avacont_bp.route("/api/avacont/sabloane-salarii", methods=["POST"])
@require_session
def post_sabloane_salarii():
    """Writes the articles the window changed."""
    corp = request.get_json(silent=True)
    if not isinstance(corp, dict):
        return json_utf8({"error": "Corp JSON lipsă sau nevalid."}, 400)
    articole, sterse, eroare = _valideaza(corp)
    if eroare:
        return json_utf8({"error": eroare}, 400)

    db_name = g.session.db_name
    conn = None
    try:
        conn = get_kbot_connection(db_name)
        conn.autocommit = False
        cursor = conn.cursor()
        if not conn.in_transaction:
            conn.start_transaction()
        eroare = _verifica_referinte(cursor, articole) or _verifica_cm(cursor, articole) or _verifica_debit_retineri(cursor, articole)
        if eroare:
            rollback(conn)
            return json_utf8({"error": eroare}, 400)
        for ida in sterse:
            cursor.execute("SELECT Clasificatie FROM Sablon_Salarii WHERE IDS = %s", (ida,))
            gasit = cursor.fetchone()
            if not gasit:
                continue
            try:
                cursor.execute("DELETE FROM Sablon_Salarii WHERE IDS = %s", (ida,))
            except mysql.connector.Error as e:
                if e.errno == errorcode.ER_ROW_IS_REFERENCED_2:
                    rollback(conn)
                    return json_utf8({"error": f"Articolul {gasit[0]} este folosit de salarii salvate și nu se poate șterge."}, 409)
                raise
        for a in articole:
            problema = _scrie_articol(cursor, a)
            if problema:
                rollback(conn)
                return json_utf8({"error": problema[0]}, problema[1])
        conn.commit()
        logger.info("[avacont.sablon_salarii] %s: %s articole salvate, %s sterse", db_name, len(articole), len(sterse))
        return json_utf8({"articole": len(articole)}, 200)
    except mysql.connector.Error as e:
        rollback(conn)
        logger.error("[avacont.sablon_salarii] salvare %s: %s", db_name, e, exc_info=True)
        return json_utf8({"error": f"Eroare la salvarea șabloanelor de salarii: {e}"}, 500)
    except Exception as e:
        rollback(conn)
        logger.error("[avacont.sablon_salarii] salvare %s: %s", db_name, e, exc_info=True)
        return json_utf8({"error": f"Eroare la salvarea șabloanelor de salarii: {e}"}, 500)
    finally:
        if conn is not None:
            conn.close()
