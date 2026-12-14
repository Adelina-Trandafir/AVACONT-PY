"""
The first list of pupils (slice BRS0-02), from the scholarship Excel file or from the rows already in «Burse».

A child is the pair (CNP of the holder, name of the child): the same pair is the same child. A new name under a holder who
already has pupils is shown with those pupils, and the operator says whether it is one of them; nothing is guessed. Every
distinct text of the «Tip bursa» column is tied once by the operator to one of the four kinds and remembered.

    row = {rand, foaie, copil, clasa, titular, cnp, iban, tip, idElev | None}
"""
from utils import partner_accounts

from ..burse import burse_reguli
from . import evidenta, reguli
from .reguli import StatEroare

MAX_ROWS = 5000


def _clean(rows):
    if not isinstance(rows, list) or not rows or len(rows) > MAX_ROWS:
        raise StatEroare("Lista de importat nu este validă.")
    result = []
    for item in rows:
        if not isinstance(item, dict):
            raise StatEroare("Un rând al listei nu este valid.")
        row = {"rand": item.get("rand"), "foaie": evidenta.text(item.get("foaie"), 255),
               "copil": evidenta.text(item.get("copil"), 255, "Numele copilului"), "clasa": evidenta.text(item.get("clasa"), 40),
               "titular": evidenta.text(item.get("titular"), 255, "Numele titularului"), "cnp": burse_reguli.curata_cnp(item.get("cnp")),
               "iban": burse_reguli.curata_iban(item.get("iban")), "tip": evidenta.text(item.get("tip"), 255),
               "idElev": evidenta.whole(item.get("idElev"), "idElev", 1, 2147483647, required=False), "motiv": ""}
        reasons = []
        if not row["copil"]:
            reasons.append("Lipsește numele copilului.")
        if not row["tip"]:
            reasons.append("Lipsește tipul bursei.")
        reason = burse_reguli.motiv_cnp(row["cnp"])
        if reason:
            reasons.append(reason)
        if row["iban"]:
            reason = burse_reguli.motiv_iban(row["iban"])
            if reason:
                reasons.append(reason)
        row["motiv"] = " ".join(reasons)
        result.append(row)
    return result


def _known(cursor, sid):
    """({(holder CNP, child): IdElev}, {holder CNP: [(IdElev, name)]})."""
    exact, by_holder = {}, {}
    for pupil in evidenta.pupils(cursor, sid):
        cnp = pupil["CnpTitular"] or ""
        if not cnp:
            continue
        exact[(cnp, reguli.nume_normal(pupil["Nume"]))] = pupil["IdElev"]
        by_holder.setdefault(cnp, []).append((pupil["IdElev"], pupil["Nume"]))
    return exact, by_holder


def _saved_kinds(cursor):
    cursor.execute("SELECT Text, Tip, Criteriu FROM BurseStat_TipuriText")
    return {reguli.nume_normal(row["Text"]): row for row in cursor.fetchall()}


def analyse(cursor, sid, rows):
    cleaned = _clean(rows)
    exact, by_holder = _known(cursor, sid)
    saved = _saved_kinds(cursor)
    kinds = {}
    result = []
    for index, row in enumerate(cleaned):
        key = reguli.nume_normal(row["tip"])
        if key and key not in kinds:
            known = saved.get(key)
            kinds[key] = {"text": row["tip"], "tip": known["Tip"] if known else "", "criteriu": (known["Criteriu"] or "") if known else ""}
        school_class = reguli.clasa_din_text(row["clasa"])
        found = exact.get((row["cnp"], reguli.nume_normal(row["copil"])))
        candidates = [] if found else [{"idElev": i, "nume": n} for i, n in by_holder.get(row["cnp"], [])]
        result.append({"index": index, "stare": "eroare" if row["motiv"] else ("existent" if found else "nou"), "motiv": row["motiv"],
                       "idElev": found, "candidati": candidates,
                       "clasaNecunoscuta": bool(row["clasa"]) and school_class is None})
    return {"tipuri": list(kinds.values()), "randuri": result}


def from_accounting(cursor, sid, an_scolar):
    """The distinct beneficiaries of the accounting months of the school year, as import rows (they carry no class)."""
    cursor.execute("SELECT c.NumeCopil, c.NumeTitular, c.CNP, c.ContIBAN, c.Explicatie, b.Banca FROM Burse_Copii c "
                   "JOIN Burse_Luni l ON l.IdLuna = c.IdLuna JOIN Burse_Banci b ON b.IdBanca = c.IdBanca "
                   "WHERE l.IdSubunitate = %s AND ((l.An = %s AND l.Luna >= 9) OR (l.An = %s AND l.Luna <= 8)) "
                   "ORDER BY l.An DESC, l.Luna DESC, c.NumeCopil, c.IdBursa", (sid, an_scolar, an_scolar + 1))
    seen, result = set(), []
    for row in cursor.fetchall():
        key = (row["CNP"], reguli.nume_normal(row["NumeCopil"]), reguli.nume_normal(row["Explicatie"]))
        if key in seen:
            continue
        seen.add(key)   # the newest account of a child comes first
        result.append({"rand": len(result) + 1, "foaie": row["Banca"], "copil": row["NumeCopil"], "clasa": "", "titular": row["NumeTitular"],
                       "cnp": row["CNP"], "iban": row["ContIBAN"], "tip": row["Explicatie"]})
    return result


def run(cursor, sid, an_scolar, rows, kinds):
    """All or nothing: one wrong row stops the import."""
    cleaned = _clean(rows)
    wrong = [r for r in cleaned if r["motiv"]]
    if wrong:
        lines = "; ".join("%s rândul %s: %s" % (r["foaie"], r["rand"], r["motiv"]) for r in wrong[:10])
        raise StatEroare("Importul nu s-a făcut: %d rânduri sunt greșite. %s" % (len(wrong), lines))
    if not isinstance(kinds, list):
        raise StatEroare("Legarea tipurilor de bursă lipsește.")
    mapping = {}
    for item in kinds:
        source = evidenta.text(item.get("text"), 255)
        tip = evidenta.text(item.get("tip"), 2)
        if tip not in reguli.TIPURI:
            raise StatEroare("Alegeți ce fel de bursă este «%s»." % source)
        criterion = evidenta.text(item.get("criteriu"), 100) or None
        mapping[reguli.nume_normal(source)] = (tip, criterion)
        cursor.execute("INSERT INTO BurseStat_TipuriText (Text, Tip, Criteriu) VALUES (%s, %s, %s) "
                       "ON DUPLICATE KEY UPDATE Tip = VALUES(Tip), Criteriu = VALUES(Criteriu)", (source, tip, criterion))
    exact, by_holder = _known(cursor, sid)
    bic = partner_accounts.read_bic(cursor)
    enrolled = evidenta.enrolments(cursor, sid, an_scolar)
    existing_rights = {key: {r["Tip"] for r in rows_ if r["SumaSupliment"] is None}
                       for key, rows_ in evidenta.rights(cursor, sid, an_scolar).items()}
    new_pupils = new_rights = 0
    for row in cleaned:
        key = reguli.nume_normal(row["tip"])
        if key not in mapping:
            raise StatEroare("Alegeți ce fel de bursă este «%s»." % row["tip"])
        tip, criterion = mapping[key]
        pair = (row["cnp"], reguli.nume_normal(row["copil"]))
        id_elev = exact.get(pair)
        if id_elev is None and row["idElev"] is not None:
            if row["idElev"] not in {i for i, _ in by_holder.get(row["cnp"], [])}:
                raise StatEroare("Elevul ales pentru «%s» nu este al acestui titular. Reluați analiza." % row["copil"], 409)
            id_elev = exact[pair] = row["idElev"]
        if id_elev is None:
            if not row["titular"]:
                raise StatEroare("Lipsește numele titularului pentru «%s»." % row["copil"])
            id_holder = evidenta.person(cursor, row["cnp"], row["titular"])
            id_cont = evidenta.account(cursor, id_holder, row["iban"], bic) if row["iban"] else None
            id_bank = evidenta.ensure_bank(cursor, sid, row["foaie"]) if row["foaie"] else None
            cursor.execute("INSERT INTO BurseStat_Elevi (IdSubunitate, Nume, IdOmTitular, IdCont, IdBanca, Plata) VALUES (%s, %s, %s, %s, %s, %s)",
                           (sid, row["copil"], id_holder, id_cont, id_bank, "V" if id_cont else None))
            id_elev = exact[pair] = cursor.lastrowid
            by_holder.setdefault(row["cnp"], []).append((id_elev, row["copil"]))
            new_pupils += 1
        school_class = reguli.clasa_din_text(row["clasa"])
        if school_class is not None and id_elev not in enrolled:
            id_class = evidenta.ensure_class(cursor, sid, an_scolar, school_class[0], school_class[1])
            cursor.execute("INSERT INTO BurseStat_Inscrieri (IdElev, IdClasa) VALUES (%s, %s)", (id_elev, id_class))
            enrolled[id_elev] = [True]
        if tip not in existing_rights.setdefault(id_elev, set()):
            cursor.execute("INSERT INTO BurseStat_Drepturi (IdElev, AnScolar, Tip, Criteriu) VALUES (%s, %s, %s, %s)",
                           (id_elev, an_scolar, tip, criterion))
            existing_rights[id_elev].add(tip)
            new_rights += 1
    return {"eleviNoi": new_pupils, "drepturiNoi": new_rights, "randuri": len(cleaned)}
