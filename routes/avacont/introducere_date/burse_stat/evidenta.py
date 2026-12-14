"""
The school records behind the statement (slice BRS0-02): classes, pupils, rights, vacations, absences. Reading and saving.
Every function takes a DICTIONARY cursor of the unit database and runs inside the caller's transaction. Rows are changed in
place (UPDATE by key); a row is inserted only when it is new.
"""
from datetime import date, timedelta

from utils import partner_accounts, persoane

from ..burse import burse_reguli
from .reguli import TIPURI, StatEroare, capete_luna


def text(value, limit=255, label="Textul"):
    result = "" if value is None else str(value).strip()
    if len(result) > limit:
        raise StatEroare("%s are peste %d de caractere." % (label, limit))
    return result


def whole(value, label, low, high, required=True):
    if value is None or value == "":
        if required:
            raise StatEroare("Câmpul «%s» lipsește." % label)
        return None
    try:
        number = int(str(value))
    except ValueError:
        raise StatEroare("Câmpul «%s» nu este un număr." % label)
    if number < low or number > high:
        raise StatEroare("Câmpul «%s» trebuie să fie între %d și %d." % (label, low, high))
    return number


def day(value, label):
    """An ISO date of the request, or None when empty."""
    if value is None or str(value).strip() == "":
        return None
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        raise StatEroare("Data «%s» nu este validă." % label)


def tri(value, label):
    """True / False / None (not confirmed)."""
    if value is None or isinstance(value, bool):
        return value
    raise StatEroare("Câmpul «%s» nu este valid." % label)


def iso(value):
    return value.isoformat() if value is not None else None


# ---------------------------------------------------------------------------------------------
# classes
# ---------------------------------------------------------------------------------------------
def classes(cursor, sid, an_scolar):
    cursor.execute("SELECT IdClasa, Nivel, Litera, DataSfarsitCursuri, DataRezultateExamen FROM BurseStat_Clase "
                   "WHERE IdSubunitate = %s AND AnScolar = %s ORDER BY Nivel, Litera", (sid, an_scolar))
    return cursor.fetchall()


def class_wire(row):
    return {"idClasa": row["IdClasa"], "nivel": row["Nivel"], "litera": row["Litera"],
            "sfarsit": iso(row["DataSfarsitCursuri"]), "rezultate": iso(row["DataRezultateExamen"])}


def ensure_class(cursor, sid, an_scolar, nivel, litera):
    cursor.execute("SELECT IdClasa FROM BurseStat_Clase WHERE IdSubunitate = %s AND AnScolar = %s AND Nivel = %s AND Litera = %s",
                   (sid, an_scolar, nivel, litera))
    row = cursor.fetchone()
    if row is not None:
        return row["IdClasa"]
    cursor.execute("INSERT INTO BurseStat_Clase (IdSubunitate, AnScolar, Nivel, Litera) VALUES (%s, %s, %s, %s)",
                   (sid, an_scolar, nivel, litera))
    return cursor.lastrowid


def save_class(cursor, sid, an_scolar, body):
    nivel = whole(body.get("nivel"), "nivel", 0, 13)
    litera = text(body.get("litera"), 20, "Litera clasei")
    sfarsit = day(body.get("sfarsit"), "sfârșitul cursurilor")
    rezultate = day(body.get("rezultate"), "rezultatele examenului")
    if rezultate is not None and (sfarsit is None or rezultate <= sfarsit):
        raise StatEroare("Rezultatele examenului vin după sfârșitul cursurilor.")
    id_clasa = whole(body.get("idClasa"), "idClasa", 1, 2147483647, required=False)
    cursor.execute("SELECT IdClasa FROM BurseStat_Clase WHERE IdSubunitate = %s AND AnScolar = %s AND Nivel = %s AND Litera = %s",
                   (sid, an_scolar, nivel, litera))
    other = cursor.fetchone()
    if other is not None and other["IdClasa"] != id_clasa:
        raise StatEroare("Clasa există deja.", 409)
    if id_clasa is None:
        cursor.execute("INSERT INTO BurseStat_Clase (IdSubunitate, AnScolar, Nivel, Litera, DataSfarsitCursuri, DataRezultateExamen) "
                       "VALUES (%s, %s, %s, %s, %s, %s)", (sid, an_scolar, nivel, litera, sfarsit, rezultate))
        return cursor.lastrowid
    cursor.execute("SELECT IdClasa FROM BurseStat_Clase WHERE IdClasa = %s AND IdSubunitate = %s AND AnScolar = %s", (id_clasa, sid, an_scolar))
    if cursor.fetchone() is None:
        raise StatEroare("Clasa aleasă nu există.", 404)
    cursor.execute("UPDATE BurseStat_Clase SET Nivel = %s, Litera = %s, DataSfarsitCursuri = %s, DataRezultateExamen = %s WHERE IdClasa = %s",
                   (nivel, litera, sfarsit, rezultate, id_clasa))
    return id_clasa


# ---------------------------------------------------------------------------------------------
# vacations and banks
# ---------------------------------------------------------------------------------------------
def vacations(cursor, an_scolar):
    cursor.execute("SELECT IdVacanta, Denumire, DeLa, PanaLa FROM BurseStat_Vacante WHERE AnScolar = %s ORDER BY DeLa", (an_scolar,))
    return cursor.fetchall()


def vacation_wire(row):
    return {"idVacanta": row["IdVacanta"], "denumire": row["Denumire"], "dela": iso(row["DeLa"]), "panala": iso(row["PanaLa"])}


def save_vacations(cursor, an_scolar, rows):
    """The whole list of the school year: a row that is not sent any more is removed."""
    if not isinstance(rows, list) or len(rows) > 50:
        raise StatEroare("Lista vacanțelor nu este validă.")
    old = {row["IdVacanta"] for row in vacations(cursor, an_scolar)}
    low, high = date(an_scolar, 9, 1), date(an_scolar + 1, 8, 31)
    kept = set()
    for item in rows:
        name = text(item.get("denumire"), 100, "Denumirea vacanței")
        first, last = day(item.get("dela"), "de la"), day(item.get("panala"), "până la")
        if not name or first is None or last is None:
            raise StatEroare("Fiecare vacanță are denumire, prima zi și ultima zi.")
        if first > last or first < low or last > high:
            raise StatEroare("Vacanța «%s» nu este în anul școlar sau începe după ce se termină." % name)
        key = whole(item.get("idVacanta"), "idVacanta", 1, 2147483647, required=False)
        if key is None:
            cursor.execute("INSERT INTO BurseStat_Vacante (AnScolar, Denumire, DeLa, PanaLa) VALUES (%s, %s, %s, %s)", (an_scolar, name, first, last))
            continue
        if key not in old:
            raise StatEroare("Lista vacanțelor s-a schimbat. Reîncărcați.", 409)
        kept.add(key)
        cursor.execute("UPDATE BurseStat_Vacante SET Denumire = %s, DeLa = %s, PanaLa = %s WHERE IdVacanta = %s", (name, first, last, key))
    for key in old - kept:
        cursor.execute("DELETE FROM BurseStat_Vacante WHERE IdVacanta = %s", (key,))


def banks(cursor, sid):
    cursor.execute("SELECT IdBanca, Banca FROM Burse_Banci WHERE IdSubunitate = %s ORDER BY Banca, IdBanca", (sid,))
    return [{"idBanca": row["IdBanca"], "banca": row["Banca"]} for row in cursor.fetchall()]


def ensure_bank(cursor, sid, name):
    """The bank of the subunit with this name, added when missing; an existing one is left as it is."""
    cursor.execute("SELECT IdBanca FROM Burse_Banci WHERE IdSubunitate = %s AND Banca = %s ORDER BY IdBanca LIMIT 1", (sid, name))
    row = cursor.fetchone()
    if row is not None:
        return row["IdBanca"]
    cursor.execute("INSERT INTO Burse_Banci (IdSubunitate, Banca, Conventie) VALUES (%s, %s, 0)", (sid, name))
    return cursor.lastrowid


def bank_of(cursor, sid, id_banca):
    cursor.execute("SELECT IdBanca FROM Burse_Banci WHERE IdBanca = %s AND IdSubunitate = %s", (id_banca, sid))
    if cursor.fetchone() is None:
        raise StatEroare("Banca aleasă nu există în subunitate.", 404)
    return id_banca


# ---------------------------------------------------------------------------------------------
# persons and accounts
# ---------------------------------------------------------------------------------------------
def person(cursor, cnp, name):
    """The IdOm of this (valid) CNP; a new person takes this name, an existing one keeps its own."""
    cursor.execute("SELECT IdOm FROM Persoane WHERE CNP = %s", (cnp,))
    row = cursor.fetchone()
    if row is not None:
        return row["IdOm"]
    if not name:
        raise StatEroare("Persoana cu CNP %s este nouă: completați numele." % cnp)
    cursor.execute("INSERT INTO Persoane (CNP, Nume) VALUES (%s, %s)", (cnp, name[:255]))
    return cursor.lastrowid


def account(cursor, id_om, iban, bic):
    return partner_accounts.ensure_account(cursor, partner_accounts.Owner(id_om=id_om), iban, None, bic)


# ---------------------------------------------------------------------------------------------
# pupils
# ---------------------------------------------------------------------------------------------
_PUPILS = ("SELECT e.IdElev, e.Nume, e.IdOm, o.CNP AS CnpElev, e.IdOmTitular, t.CNP AS CnpTitular, t.Nume AS NumeTitular, "
           "e.IdCont, c.IBAN, e.IdBanca, b.Banca, e.Plata FROM BurseStat_Elevi e "
           "LEFT JOIN Persoane o ON o.IdOm = e.IdOm LEFT JOIN Persoane t ON t.IdOm = e.IdOmTitular "
           "LEFT JOIN Parteneri_Conturi c ON c.IdCont = e.IdCont LEFT JOIN Burse_Banci b ON b.IdBanca = e.IdBanca "
           "WHERE e.IdSubunitate = %s ORDER BY e.Nume, e.IdElev")


def pupils(cursor, sid):
    cursor.execute(_PUPILS, (sid,))
    return cursor.fetchall()


def enrolments(cursor, sid, an_scolar):
    """{IdElev: [enrolments of the school year, oldest first]}."""
    cursor.execute("SELECT i.IdInscriere, i.IdElev, i.IdClasa, i.DeLa, i.PanaLa, i.FaraSocialaVara, i.PrezentExamen, "
                   "k.Nivel, k.Litera, k.DataSfarsitCursuri, k.DataRezultateExamen FROM BurseStat_Inscrieri i "
                   "JOIN BurseStat_Clase k ON k.IdClasa = i.IdClasa WHERE k.IdSubunitate = %s AND k.AnScolar = %s "
                   "ORDER BY i.IdElev, i.DeLa, i.IdInscriere", (sid, an_scolar))
    result = {}
    for row in cursor.fetchall():
        result.setdefault(row["IdElev"], []).append(row)
    return result


def rights(cursor, sid, an_scolar):
    """{IdElev: [rights of the school year]}."""
    cursor.execute("SELECT d.* FROM BurseStat_Drepturi d JOIN BurseStat_Elevi e ON e.IdElev = d.IdElev "
                   "WHERE e.IdSubunitate = %s AND d.AnScolar = %s ORDER BY d.IdElev, d.Tip, d.IdDrept", (sid, an_scolar))
    result = {}
    for row in cursor.fetchall():
        result.setdefault(row["IdElev"], []).append(row)
    return result


def enrolment_at(rows, when):
    """The enrolment that covers this day (the newest one), or None."""
    found = None
    for row in rows or []:
        if (row["DeLa"] is None or row["DeLa"] <= when) and (row["PanaLa"] is None or row["PanaLa"] >= when):
            found = row
    return found


def _flag(value):
    return None if value is None else bool(value)


def right_wire(row):
    return {"idDrept": row["IdDrept"], "tip": row["Tip"], "criteriu": row["Criteriu"] or "", "dela": iso(row["DeLa"]),
            "panala": iso(row["PanaLa"]), "suma": None if row["SumaSupliment"] is None else float(row["SumaSupliment"]),
            "sursa": row["SursaSupliment"] or "", "actNumar": row["ActNumar"] or "", "actData": iso(row["ActData"]),
            "motiv": row["MotivIncetare"] or ""}


def pupil_wires(cursor, sid, an_scolar, today=None):
    today = today or date.today()
    start, end = date(an_scolar, 9, 1), date(an_scolar + 1, 8, 31)
    when = min(max(today, start), end)
    classes_of, rights_of = enrolments(cursor, sid, an_scolar), rights(cursor, sid, an_scolar)
    result = []
    for row in pupils(cursor, sid):
        history = classes_of.get(row["IdElev"], [])
        current = enrolment_at(history, when) or (history[-1] if history else None)
        result.append({"idElev": row["IdElev"], "nume": row["Nume"], "cnpElev": row["CnpElev"] or "",
                       "cnpTitular": row["CnpTitular"] or "", "numeTitular": row["NumeTitular"] or "", "iban": row["IBAN"] or "",
                       "idBanca": row["IdBanca"], "banca": row["Banca"] or "", "plata": row["Plata"] or "",
                       "idClasa": current["IdClasa"] if current else None,
                       "faraSocialaVara": _flag(current["FaraSocialaVara"]) if current else None,
                       "prezentExamen": _flag(current["PrezentExamen"]) if current else None,
                       "drepturi": [right_wire(r) for r in rights_of.get(row["IdElev"], [])]})
    return result


def _pupil_of(cursor, sid, id_elev):
    cursor.execute("SELECT IdElev FROM BurseStat_Elevi WHERE IdElev = %s AND IdSubunitate = %s FOR UPDATE", (id_elev, sid))
    if cursor.fetchone() is None:
        raise StatEroare("Elevul ales nu există în subunitate. Reîncărcați lista.", 404)
    return id_elev


def _months_only(first, last):
    """A right is given for whole months: the rule for part of a month is not decided, so it is not guessed."""
    if first is not None and first.day != 1:
        raise StatEroare("Dreptul se dă pe luni întregi: «De la» este prima zi a unei luni.")
    if last is not None and last != capete_luna(last.year, last.month)[1]:
        raise StatEroare("Dreptul se dă pe luni întregi: «Până la» este ultima zi a unei luni.")
    if first is not None and last is not None and first > last:
        raise StatEroare("«De la» este după «Până la».")


def save_rights(cursor, id_elev, an_scolar, rows):
    """The rights of a pupil for the school year. A right is never removed: it is ended with «Până la» and a reason."""
    if not isinstance(rows, list) or len(rows) > 40:
        raise StatEroare("Lista drepturilor nu este validă.")
    cursor.execute("SELECT IdDrept FROM BurseStat_Drepturi WHERE IdElev = %s AND AnScolar = %s", (id_elev, an_scolar))
    old = {row["IdDrept"] for row in cursor.fetchall()}
    cleaned = []
    low, high = date(an_scolar, 9, 1), date(an_scolar + 1, 8, 31)
    for item in rows:
        tip = text(item.get("tip"), 2)
        if tip not in TIPURI:
            raise StatEroare("Alegeți tipul bursei.")
        first, last = day(item.get("dela"), "de la"), day(item.get("panala"), "până la")
        _months_only(first, last)
        if (first is not None and first > high) or (last is not None and last < low):
            raise StatEroare("Perioada bursei de %s este în afara anului școlar." % TIPURI[tip])
        amount = item.get("suma")
        if amount is not None and str(amount).strip() != "":
            amount = burse_reguli.suma_din(amount)
            if amount is None or amount <= 0:
                raise StatEroare("Suma suplimentului este pozitivă, cu cel mult două zecimale.")
        else:
            amount = None
        cleaned.append({"key": whole(item.get("idDrept"), "idDrept", 1, 2147483647, required=False), "tip": tip,
                        "criteriu": text(item.get("criteriu"), 100) or None, "dela": first, "panala": last, "suma": amount,
                        "sursa": text(item.get("sursa"), 255) or None, "act": text(item.get("actNumar"), 50) or None,
                        "actData": day(item.get("actData"), "data actului"), "motiv": text(item.get("motiv"), 255) or None})
    sent = [c["key"] for c in cleaned if c["key"] is not None]
    if len(sent) != len(set(sent)) or set(sent) != old:
        raise StatEroare("Drepturile elevului s-au schimbat între timp. Reîncărcați.", 409)
    base = [c for c in cleaned if c["suma"] is None]
    for i, a in enumerate(base):
        for b in base[i + 1:]:
            if a["tip"] == b["tip"] and (a["dela"] or low) <= (b["panala"] or high) and (b["dela"] or low) <= (a["panala"] or high):
                raise StatEroare("Elevul are două drepturi de %s pe aceeași perioadă. Se acordă o singură bursă de un tip." % TIPURI[a["tip"]])
    for c in cleaned:
        values = (c["tip"], c["criteriu"], c["dela"], c["panala"], c["suma"], c["sursa"], c["act"], c["actData"], c["motiv"])
        if c["key"] is None:
            cursor.execute("INSERT INTO BurseStat_Drepturi (Tip, Criteriu, DeLa, PanaLa, SumaSupliment, SursaSupliment, ActNumar, ActData, "
                           "MotivIncetare, IdElev, AnScolar) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)", values + (id_elev, an_scolar))
        else:
            cursor.execute("UPDATE BurseStat_Drepturi SET Tip = %s, Criteriu = %s, DeLa = %s, PanaLa = %s, SumaSupliment = %s, "
                           "SursaSupliment = %s, ActNumar = %s, ActData = %s, MotivIncetare = %s WHERE IdDrept = %s", values + (c["key"],))


def set_class(cursor, sid, id_elev, an_scolar, id_clasa, from_day):
    """Puts the pupil in a class. A change of class closes the old enrolment the day before `from_day`."""
    history = enrolments(cursor, sid, an_scolar).get(id_elev, [])
    current = history[-1] if history else None
    if id_clasa is None:
        if current is not None:
            raise StatEroare("Elevul are deja o clasă în anul școlar; alegeți clasa.")
        return
    cursor.execute("SELECT IdClasa FROM BurseStat_Clase WHERE IdClasa = %s AND IdSubunitate = %s AND AnScolar = %s", (id_clasa, sid, an_scolar))
    if cursor.fetchone() is None:
        raise StatEroare("Clasa aleasă nu există în anul școlar.", 404)
    if current is None:
        cursor.execute("INSERT INTO BurseStat_Inscrieri (IdElev, IdClasa, DeLa) VALUES (%s, %s, %s)", (id_elev, id_clasa, from_day))
        return
    if current["IdClasa"] == id_clasa:
        return
    if from_day is None:
        raise StatEroare("Elevul își schimbă clasa: completați data de la care este în clasa nouă.")
    if current["DeLa"] is not None and from_day <= current["DeLa"]:
        raise StatEroare("Data transferului este după data de la care elevul este în clasa actuală.")
    cursor.execute("UPDATE BurseStat_Inscrieri SET PanaLa = %s WHERE IdInscriere = %s", (from_day - timedelta(days=1), current["IdInscriere"]))
    cursor.execute("INSERT INTO BurseStat_Inscrieri (IdElev, IdClasa, DeLa) VALUES (%s, %s, %s)", (id_elev, id_clasa, from_day))


def save_pupil(cursor, sid, an_scolar, body, bic):
    name = text(body.get("nume"), 255, "Numele elevului")
    if not name:
        raise StatEroare("Completați numele elevului.")
    cnp_pupil = burse_reguli.curata_cnp(body.get("cnpElev"))
    cnp_holder = burse_reguli.curata_cnp(body.get("cnpTitular"))
    holder_name = text(body.get("numeTitular"), 255, "Numele titularului")
    iban = burse_reguli.curata_iban(body.get("iban"))
    plata = text(body.get("plata"), 1)
    if plata not in ("", "V", "N"):
        raise StatEroare("Modul de plată nu este valid.")
    for cnp, who in ((cnp_pupil, "elevului"), (cnp_holder, "titularului")):
        if cnp and not persoane.cnp_of(cnp):
            raise StatEroare("CNP-ul %s nu este valid." % who)
    if iban:
        reason = burse_reguli.motiv_iban(iban)
        if reason:
            raise StatEroare(reason)
        if not cnp_holder:
            raise StatEroare("Un cont are un titular: completați CNP-ul titularului.")
    id_om = person(cursor, cnp_pupil, name) if cnp_pupil else None
    id_holder = person(cursor, cnp_holder, holder_name) if cnp_holder else None
    id_cont = account(cursor, id_holder, iban, bic) if iban else None
    new_bank = text(body.get("bancaNoua"), 255, "Numele băncii")
    id_banca = whole(body.get("idBanca"), "idBanca", 1, 2147483647, required=False)
    if new_bank:
        id_banca = ensure_bank(cursor, sid, new_bank)
    elif id_banca is not None:
        bank_of(cursor, sid, id_banca)

    id_elev = whole(body.get("idElev"), "idElev", 1, 2147483647, required=False)
    if id_om is not None:
        cursor.execute("SELECT IdElev FROM BurseStat_Elevi WHERE IdSubunitate = %s AND IdOm = %s", (sid, id_om))
        other = cursor.fetchone()
        if other is not None and other["IdElev"] != id_elev:
            raise StatEroare("Există deja un elev cu acest CNP.", 409)
    values = (name, id_om, id_holder, id_cont, id_banca, plata or None)
    if id_elev is None:
        cursor.execute("INSERT INTO BurseStat_Elevi (Nume, IdOm, IdOmTitular, IdCont, IdBanca, Plata, IdSubunitate) "
                       "VALUES (%s, %s, %s, %s, %s, %s, %s)", values + (sid,))
        id_elev = cursor.lastrowid
    else:
        _pupil_of(cursor, sid, id_elev)
        cursor.execute("UPDATE BurseStat_Elevi SET Nume = %s, IdOm = %s, IdOmTitular = %s, IdCont = %s, IdBanca = %s, Plata = %s WHERE IdElev = %s",
                       values + (id_elev,))
    set_class(cursor, sid, id_elev, an_scolar, whole(body.get("idClasa"), "idClasa", 1, 2147483647, required=False),
              day(body.get("claseDeLa"), "data transferului"))
    save_rights(cursor, id_elev, an_scolar, body.get("drepturi") or [])
    return id_elev


def save_conditions(cursor, sid, an_scolar, body):
    """The two confirmations of the school on the current enrolment of a pupil."""
    id_elev = _pupil_of(cursor, sid, whole(body.get("idElev"), "idElev", 1, 2147483647))
    history = enrolments(cursor, sid, an_scolar).get(id_elev, [])
    if not history:
        raise StatEroare("Alegeți întâi clasa elevului.")
    cursor.execute("UPDATE BurseStat_Inscrieri SET FaraSocialaVara = %s, PrezentExamen = %s WHERE IdInscriere = %s",
                   (tri(body.get("faraSocialaVara"), "vara"), tri(body.get("prezentExamen"), "examen"), history[-1]["IdInscriere"]))


# ---------------------------------------------------------------------------------------------
# absences
# ---------------------------------------------------------------------------------------------
def absences(cursor, sid, an, luna):
    cursor.execute("SELECT a.IdElev, a.NrNemotivate, a.Decizie, a.ActDecizie FROM BurseStat_Absente a "
                   "JOIN BurseStat_Elevi e ON e.IdElev = a.IdElev WHERE e.IdSubunitate = %s AND a.An = %s AND a.Luna = %s", (sid, an, luna))
    return {row["IdElev"]: row for row in cursor.fetchall()}


def save_absences(cursor, sid, an, luna, rows):
    """Only the rows the operator changed are sent. An empty count with no decision means «not confirmed» again."""
    if not isinstance(rows, list) or len(rows) > 5000:
        raise StatEroare("Lista absențelor nu este validă.")
    for item in rows:
        id_elev = _pupil_of(cursor, sid, whole(item.get("idElev"), "idElev", 1, 2147483647))
        count = whole(item.get("nr"), "absențe nemotivate", 0, 2000, required=False)
        decision = text(item.get("decizie"), 1) or None
        if decision not in (None, "S", "R"):
            raise StatEroare("Decizia nu este validă.")
        act = text(item.get("act"), 100, "Actul deciziei") or None
        if count is None:
            if decision is not None or act is not None:
                raise StatEroare("O decizie se trece împreună cu numărul de absențe (poate fi 0).")
            cursor.execute("DELETE FROM BurseStat_Absente WHERE IdElev = %s AND An = %s AND Luna = %s", (id_elev, an, luna))
            continue
        cursor.execute("INSERT INTO BurseStat_Absente (IdElev, An, Luna, NrNemotivate, Decizie, ActDecizie) VALUES (%s, %s, %s, %s, %s, %s) "
                       "ON DUPLICATE KEY UPDATE NrNemotivate = VALUES(NrNemotivate), Decizie = VALUES(Decizie), ActDecizie = VALUES(ActDecizie)",
                       (id_elev, an, luna, count, decision, act))
