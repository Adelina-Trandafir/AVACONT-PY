"""Citirea și salvarea unei luni de navetă (SLICE-SC01-05).

Rândurile se modifică pe loc: UPDATE pe cheia rândului, INSERT numai pentru rândul nou, DELETE numai pentru rândul scos.
Un decont legat de o operație contabilă, de un ordin de plată sau de un extras nu se mai modifică și nu se mai șterge.
"""

from . import calendar_work, decont
from .catalog import NavetaError


# The values the user types; a locked settlement must come back with all of them unchanged.
INPUT_KEYS = ("idOm", "mod", "perioada", "ruta", "document", "zile", "zileBaza", "documentBani", "referintaBani",
              "motivBilet", "autoEligibil", "documentReferinta", "catalog", "sumaBani")
DAY_KEYS = ("zileProgram", "zilePrezente", "zileConcediu", "zileSuspendate")

COLUMNS = ("IdPontaj", "Fel", "Perioada", "Ruta", "Document", "Zile", "ZileBaza", "DocumentBani", "ReferintaBani",
           "MotivBilet", "AutoEligibil", "DocumentReferinta", "Revizie", "Grupa", "CodTraseu", "Produs", "StatiePlecareNr",
           "StatieSosireNr", "StatiePlecare", "StatieSosire", "IdMatrice", "TarifBani", "TarifZile", "TarifPdf",
           "TarifPagina", "TarifSursa", "BazaBani", "SumaBani")


def header(p_cursor, p_sid, p_month, p_lock=False):
    p_cursor.execute("SELECT IdLuna, Versiune, Inchisa, HotarareCA FROM NavetaCadre_Luni WHERE IdSubunitate = %s AND Luna = %s"
                     + (" FOR UPDATE" if p_lock else ""), (p_sid, p_month))
    return p_cursor.fetchone()


def _presence_rows(p_cursor, p_id):
    p_cursor.execute(
        "SELECT p.IdPontaj AS idPontaj, p.IdOm AS idOm, o.Nume AS nume, o.CNP AS cnp, IFNULL(o.Oras, '') AS oras, "
        "p.ZileProgram AS zileProgram, "
        "p.ZilePrezente AS zilePrezente, p.ZileConcediu AS zileConcediu, p.ZileSuspendate AS zileSuspendate "
        "FROM NavetaCadre_Pontaj p JOIN Persoane o ON o.IdOm = p.IdOm WHERE p.IdLuna = %s ORDER BY o.Nume, p.IdPontaj", (p_id,))
    return p_cursor.fetchall()


def _expense_rows(p_cursor, p_id):
    p_cursor.execute(
        "SELECT d.*, p.IdOm, "
        "(EXISTS(SELECT 1 FROM NavetaCadre_Operatii x WHERE x.IdDecont = d.IdDecont) "
        " OR EXISTS(SELECT 1 FROM NavetaCadre_OPuri y WHERE y.IdDecont = d.IdDecont) "
        " OR EXISTS(SELECT 1 FROM NavetaCadre_Extrase z WHERE z.IdDecont = d.IdDecont)) AS Blocat "
        "FROM NavetaCadre_Deconturi d JOIN NavetaCadre_Pontaj p ON p.IdPontaj = d.IdPontaj "
        "WHERE p.IdLuna = %s ORDER BY d.IdDecont", (p_id,))
    return [_wire(row) for row in p_cursor.fetchall()]


def _wire(p_row):
    selected, tariff = None, None
    if p_row["Produs"] is not None:
        selected = {"revizie": p_row["Revizie"], "grupa": p_row["Grupa"], "cod": p_row["CodTraseu"], "produs": p_row["Produs"],
                    "plecare": p_row["StatiePlecareNr"], "sosire": p_row["StatieSosireNr"]}
        tariff = {"bani": p_row["TarifBani"], "matrice": p_row["IdMatrice"], "pdf": p_row["TarifPdf"],
                  "pagina": p_row["TarifPagina"], "sursa": p_row["TarifSursa"], "statiePlecare": p_row["StatiePlecare"],
                  "statieSosire": p_row["StatieSosire"], "zile": p_row["TarifZile"]}
    return {"idDecont": p_row["IdDecont"], "idOm": p_row["IdOm"], "mod": p_row["Fel"], "perioada": p_row["Perioada"] or "",
            "ruta": p_row["Ruta"], "document": p_row["Document"], "zile": p_row["Zile"], "zileBaza": p_row["ZileBaza"] or 0,
            "documentBani": p_row["DocumentBani"], "referintaBani": p_row["ReferintaBani"] or 0,
            "motivBilet": p_row["MotivBilet"] or "", "autoEligibil": bool(p_row["AutoEligibil"]),
            "documentReferinta": p_row["DocumentReferinta"] or "", "catalog": selected, "tarif": tariff,
            "bazaBani": p_row["BazaBani"], "sumaBani": p_row["SumaBani"], "blocat": bool(p_row["Blocat"])}


def read(p_cursor, p_sid, p_month):
    head = header(p_cursor, p_sid, p_month)
    working = calendar_work.month_calendar(p_cursor, p_month)
    if head is None:
        return {"versiune": 0, "inchisa": False, "hotarareCA": "", "prezenta": [], "deconturi": [], "calendar": working}
    return {"versiune": head["Versiune"], "inchisa": bool(head["Inchisa"]), "hotarareCA": head["HotarareCA"] or "",
            "prezenta": _presence_rows(p_cursor, head["IdLuna"]), "deconturi": _expense_rows(p_cursor, head["IdLuna"]),
            "calendar": working}


def _check_other_subunits(p_cursor, p_month, p_month_id, p_people, p_expenses):
    """The one-monthly-subscription rule holds per person, whatever the subunit."""
    people = sorted({item["idOm"] for item in p_expenses if decont.is_monthly(item)})
    if not people:
        return
    marks = ",".join(["%s"] * len(people))
    p_cursor.execute(
        "SELECT p.IdOm FROM NavetaCadre_Deconturi d JOIN NavetaCadre_Pontaj p ON p.IdPontaj = d.IdPontaj "
        "JOIN NavetaCadre_Luni l ON l.IdLuna = p.IdLuna "
        f"WHERE l.Luna = %s AND l.IdLuna <> %s AND p.IdOm IN ({marks}) AND (d.Fel = 'auto' OR d.Perioada = 'L') LIMIT 1",
        (p_month, p_month_id, *people))
    row = p_cursor.fetchone()
    if row is not None:
        raise NavetaError(f"{p_people[row['IdOm']]['nume']} are deja un abonament lunar în această lună, în altă subunitate.", 409)


def _check_locked(p_old_people, p_old_expenses, p_people, p_by_id):
    for expense_id, old in p_old_expenses.items():
        if not old["blocat"]:
            continue
        person = p_old_people[old["idOm"]]
        label = f"{person['nume']}, documentul {old['document']}"
        new = p_by_id.get(expense_id)
        if new is None or any(old[key] != new[key] for key in INPUT_KEYS):
            raise NavetaError(f"{label}: decontul are operații contabile sau ordin de plată și nu mai poate fi modificat sau șters.",
                              409)
        current = p_people[old["idOm"]]
        if any(person[key] != current[key] for key in DAY_KEYS):
            raise NavetaError(f"{label}: pontajul nu mai poate fi modificat, există operații contabile sau ordin de plată.", 409)


def _values(p_pontaj_id, p_item):
    selected = p_item["catalog"] or {}
    tariff = p_item["tarif"] or {}
    return (p_pontaj_id, p_item["mod"], p_item["perioada"] or None, p_item["ruta"], p_item["document"], p_item["zile"],
            p_item["zileBaza"] or None, p_item["documentBani"], p_item["referintaBani"] or None, p_item["motivBilet"] or None,
            p_item["autoEligibil"], p_item["documentReferinta"] or None, selected.get("revizie"), selected.get("grupa"),
            selected.get("cod"), selected.get("produs"), selected.get("plecare"), selected.get("sosire"),
            tariff.get("statiePlecare"), tariff.get("statieSosire"), tariff.get("matrice"), tariff.get("bani"),
            tariff.get("zile"), tariff.get("pdf"), tariff.get("pagina"), tariff.get("sursa"), p_item["bazaBani"],
            p_item["sumaBani"])


def _write(p_cursor, p_month_id, p_old_people, p_old_expenses, p_people, p_expenses):
    kept = {item["idDecont"] for item in p_expenses if item["idDecont"]}
    for expense_id in p_old_expenses:
        if expense_id not in kept:
            p_cursor.execute("DELETE FROM NavetaCadre_Deconturi WHERE IdDecont = %s", (expense_id,))

    presence_ids = {}
    for person_id, row in p_people.items():
        days = tuple(row[key] for key in DAY_KEYS)
        old = p_old_people.get(person_id)
        if old is None:
            p_cursor.execute("INSERT INTO NavetaCadre_Pontaj (IdLuna, IdOm, ZileProgram, ZilePrezente, ZileConcediu, ZileSuspendate) "
                             "VALUES (%s, %s, %s, %s, %s, %s)", (p_month_id, person_id, *days))
            presence_ids[person_id] = p_cursor.lastrowid
        else:
            presence_ids[person_id] = old["idPontaj"]
            p_cursor.execute("UPDATE NavetaCadre_Pontaj SET ZileProgram = %s, ZilePrezente = %s, ZileConcediu = %s, "
                             "ZileSuspendate = %s WHERE IdPontaj = %s", (*days, old["idPontaj"]))

    assignments = ", ".join(f"{column} = %s" for column in COLUMNS)
    marks = ", ".join(["%s"] * len(COLUMNS))
    for item in p_expenses:
        values = _values(presence_ids[item["idOm"]], item)
        if item["idDecont"]:
            p_cursor.execute(f"UPDATE NavetaCadre_Deconturi SET {assignments} WHERE IdDecont = %s", (*values, item["idDecont"]))
        else:
            p_cursor.execute(f"INSERT INTO NavetaCadre_Deconturi ({', '.join(COLUMNS)}) VALUES ({marks})", values)

    # Last: a settlement may have moved from a removed person to another one.
    for person_id, old in p_old_people.items():
        if person_id not in p_people:
            p_cursor.execute("DELETE FROM NavetaCadre_Pontaj WHERE IdPontaj = %s", (old["idPontaj"],))


def save(p_cursor, p_sid, p_month, p_version, p_approval, p_presence_rows, p_expense_rows):
    """p_approval: the board decision when the month is closed, else None. Runs inside the caller's transaction."""
    p_cursor.execute("INSERT INTO NavetaCadre_Luni (IdSubunitate, Luna) VALUES (%s, %s) ON DUPLICATE KEY UPDATE Luna = Luna",
                     (p_sid, p_month))
    head = header(p_cursor, p_sid, p_month, p_lock=True)
    if head["Inchisa"] or head["Versiune"] != p_version:
        raise NavetaError("Luna a fost modificată sau închisă între timp. Reîncărcați datele.", 409)
    month_id = head["IdLuna"]
    old_people = {row["idOm"]: row for row in _presence_rows(p_cursor, month_id)}
    old_expenses = {row["idDecont"]: row for row in _expense_rows(p_cursor, month_id)}

    people = decont.presence(p_cursor, p_month, p_presence_rows)
    expenses = decont.expenses(p_cursor, p_month, people, p_expense_rows)
    sent = [item["idDecont"] for item in expenses if item["idDecont"]]
    if len(sent) != len(set(sent)) or any(expense_id not in old_expenses for expense_id in sent):
        raise NavetaError("Deconturile trimise nu se potrivesc cu luna. Reîncărcați datele.", 409)
    if p_approval is not None and not expenses:
        raise NavetaError("Introduceți cel puțin un decont înainte de închiderea lunii.")
    _check_other_subunits(p_cursor, p_month, month_id, people, expenses)
    _check_locked(old_people, old_expenses, people, {item["idDecont"]: item for item in expenses if item["idDecont"]})

    _write(p_cursor, month_id, old_people, old_expenses, people, expenses)
    p_cursor.execute("UPDATE NavetaCadre_Luni SET Versiune = Versiune + 1, Inchisa = %s, HotarareCA = %s WHERE IdLuna = %s",
                     (p_approval is not None, p_approval, month_id))
