"""
The monthly statement (slice BRS0-02): add a month, calculate, validate, new revision, read.

In work (L) -> calculated (C) -> validated (V). A validated revision is never touched again; a change needs a new revision, and
only while none of its rows was taken into the accounting. Calculating changes the rows in place.
"""
from decimal import Decimal

from utils.database import COMMON_DB

from . import editii, evidenta, reguli
from .reguli import StatEroare

_ROW_KEYS = ("IdElev", "IdDrept", "IdClasa", "IdEditie", "Cuantum", "NZL", "NZV", "Suma", "Motiv", "NumeElev", "NumeTitular", "CNPTitular", "IBAN", "Plata")


def holidays(cursor, year):
    cursor.execute(f"SELECT Data FROM {COMMON_DB}.ZileLibere WHERE Data >= %s AND Data < %s", (f"{year}-01-01", f"{year + 1}-01-01"))
    return {row["Data"] for row in cursor.fetchall()}


def compute(cursor, sid, an, luna):
    """The positions of a month, from the records as they are now."""
    an_scolar = reguli.an_scolar_al(an, luna)
    first, last = reguli.capete_luna(an, luna)
    free_days, breaks = holidays(cursor, an), evidenta.vacations(cursor, an_scolar)
    edition, edition_reason = editii.pentru_luna(editii.load(cursor), an, luna)
    classes_of = evidenta.enrolments(cursor, sid, an_scolar)
    rights_of = evidenta.rights(cursor, sid, an_scolar)
    absent = evidenta.absences(cursor, sid, an, luna)
    result = []
    for pupil in evidenta.pupils(cursor, sid):
        key = pupil["IdElev"]
        active = [r for r in rights_of.get(key, []) if (r["DeLa"] is None or r["DeLa"] <= last) and (r["PanaLa"] is None or r["PanaLa"] >= first)]
        if not active:
            continue
        history = classes_of.get(key, [])
        enrolment = evidenta.enrolment_at(history, last) or evidenta.enrolment_at(history, first)
        for right in active:
            amount = reguli.cuantum_pentru(right, edition)
            position = reguli.calculeaza_pozitia(an, luna, right, edition, edition_reason, enrolment, enrolment, absent.get(key), free_days, breaks)
            result.append({"IdElev": key, "IdDrept": right["IdDrept"], "IdClasa": enrolment["IdClasa"] if enrolment else None,
                           "IdEditie": edition["IdEditie"] if edition else None,
                           "Cuantum": amount if amount is not None else Decimal("0.00"), "NZL": position["nzl"], "NZV": position["nzv"],
                           "Suma": position["suma"], "Motiv": position["motiv"], "NumeElev": pupil["Nume"], "NumeTitular": pupil["NumeTitular"],
                           "CNPTitular": pupil["CnpTitular"], "IBAN": pupil["IBAN"], "Plata": pupil["Plata"]})
    return result


def header(cursor, sid, id_stat, lock=False):
    cursor.execute("SELECT * FROM BurseStat_Luni WHERE IdStat = %s AND IdSubunitate = %s" + (" FOR UPDATE" if lock else ""), (id_stat, sid))
    row = cursor.fetchone()
    if row is None:
        raise StatEroare("Statul ales nu există. Reîncărcați lista.", 404)
    return row


def latest(cursor, head):
    cursor.execute("SELECT MAX(Revizie) AS R FROM BurseStat_Luni WHERE IdSubunitate = %s AND An = %s AND Luna = %s",
                   (head["IdSubunitate"], head["An"], head["Luna"]))
    return cursor.fetchone()["R"] == head["Revizie"]


def months(cursor, sid, an_scolar):
    """The added months of the school year, the newest revision of each."""
    cursor.execute("SELECT s.IdStat, s.An, s.Luna, s.Revizie, s.Stare, s.ValidatDe, s.ValidatLa, "
                   "COUNT(r.IdRand) AS Randuri, COALESCE(SUM(r.Suma), 0) AS Total, COALESCE(SUM(r.IdBursa IS NOT NULL), 0) AS Preluate "
                   "FROM BurseStat_Luni s LEFT JOIN BurseStat_Randuri r ON r.IdStat = s.IdStat "
                   "WHERE s.IdSubunitate = %s AND ((s.An = %s AND s.Luna >= 9) OR (s.An = %s AND s.Luna <= 8)) "
                   "AND s.Revizie = (SELECT MAX(x.Revizie) FROM BurseStat_Luni x WHERE x.IdSubunitate = s.IdSubunitate AND x.An = s.An AND x.Luna = s.Luna) "
                   "GROUP BY s.IdStat, s.An, s.Luna, s.Revizie, s.Stare, s.ValidatDe, s.ValidatLa ORDER BY s.An DESC, s.Luna DESC",
                   (sid, an_scolar, an_scolar + 1))
    return [month_wire(row) for row in cursor.fetchall()]


def month_wire(row):
    return {"idStat": row["IdStat"], "an": row["An"], "luna": row["Luna"], "revizie": row["Revizie"], "stare": row["Stare"],
            "validatDe": row["ValidatDe"] or "", "validatLa": row["ValidatLa"].isoformat() if row["ValidatLa"] else None,
            "randuri": int(row["Randuri"]), "total": float(row["Total"]), "preluate": int(row["Preluate"])}


def add_month(cursor, sid, an_scolar, an, luna):
    if (an, luna) not in reguli.luni_an_scolar(an_scolar):
        raise StatEroare("Luna nu face parte din anul școlar ales.")
    cursor.execute("SELECT IdStat FROM BurseStat_Luni WHERE IdSubunitate = %s AND An = %s AND Luna = %s LIMIT 1", (sid, an, luna))
    if cursor.fetchone() is not None:
        raise StatEroare("Luna este deja adăugată.", 409)
    cursor.execute("INSERT INTO BurseStat_Luni (IdSubunitate, An, Luna, Revizie, Stare) VALUES (%s, %s, %s, 1, 'L')", (sid, an, luna))
    return cursor.lastrowid


def _stored(cursor, id_stat):
    cursor.execute("SELECT * FROM BurseStat_Randuri WHERE IdStat = %s ORDER BY IdRand", (id_stat,))
    return cursor.fetchall()


def calculate(cursor, sid, id_stat):
    head = header(cursor, sid, id_stat, lock=True)
    if head["Stare"] == "V":
        raise StatEroare("Statul este validat. Pentru o schimbare faceți o revizie nouă.", 409)
    fresh = compute(cursor, sid, head["An"], head["Luna"])
    old = {(row["IdElev"], row["IdDrept"]): row for row in _stored(cursor, id_stat)}
    assignments = ", ".join(f"{column} = %s" for column in _ROW_KEYS)
    for row in fresh:
        values = tuple(row[column] for column in _ROW_KEYS)
        existing = old.pop((row["IdElev"], row["IdDrept"]), None)
        if existing is None:
            cursor.execute(f"INSERT INTO BurseStat_Randuri (IdStat, {', '.join(_ROW_KEYS)}) VALUES (%s, {', '.join(['%s'] * len(_ROW_KEYS))})",
                           (id_stat,) + values)
        else:
            cursor.execute(f"UPDATE BurseStat_Randuri SET {assignments} WHERE IdRand = %s", values + (existing["IdRand"],))
    for row in old.values():   # a right that is no longer active in the month
        cursor.execute("DELETE FROM BurseStat_Randuri WHERE IdRand = %s", (row["IdRand"],))
    cursor.execute("UPDATE BurseStat_Luni SET Stare = 'C' WHERE IdStat = %s", (id_stat,))


def _same(value):
    if isinstance(value, (Decimal, float)):
        return Decimal(str(value)).quantize(Decimal("0.01"))
    return value


def validate(cursor, sid, id_stat, user):
    head = header(cursor, sid, id_stat, lock=True)
    if head["Stare"] == "V":
        raise StatEroare("Statul este deja validat.", 409)
    if head["Stare"] != "C":
        raise StatEroare("Calculați statul înainte de validare.", 409)
    stored = {(row["IdElev"], row["IdDrept"]): tuple(_same(row[c]) for c in _ROW_KEYS) for row in _stored(cursor, id_stat)}
    fresh = {(row["IdElev"], row["IdDrept"]): tuple(_same(row[c]) for c in _ROW_KEYS) for row in compute(cursor, sid, head["An"], head["Luna"])}
    if stored != fresh:
        raise StatEroare("Datele s-au schimbat după calcul. Apăsați «Calculează» și verificați din nou.", 409)
    if not stored:
        raise StatEroare("Statul nu are nicio poziție.")
    index = _ROW_KEYS.index("Suma")
    blocked = sum(1 for values in stored.values() if values[index] is None)
    if blocked:
        raise StatEroare("%d poziții sunt nelămurite. Rezolvați-le înainte de validare." % blocked)
    cursor.execute("UPDATE BurseStat_Luni SET Stare = 'V', ValidatDe = %s, ValidatLa = NOW() WHERE IdStat = %s", (str(user or "")[:100], id_stat))


def new_revision(cursor, sid, id_stat, reason):
    head = header(cursor, sid, id_stat, lock=True)
    if head["Stare"] != "V" or not latest(cursor, head):
        raise StatEroare("O revizie nouă se face numai peste ultima variantă validată.", 409)
    cursor.execute("SELECT COUNT(*) AS N FROM BurseStat_Randuri WHERE IdStat = %s AND IdBursa IS NOT NULL", (id_stat,))
    if cursor.fetchone()["N"]:
        raise StatEroare("Statul a fost preluat în «Burse». Rectificarea după preluare nu este încă disponibilă.", 409)
    if not reason:
        raise StatEroare("Scrieți de ce faceți o revizie nouă.")
    cursor.execute("INSERT INTO BurseStat_Luni (IdSubunitate, An, Luna, Revizie, Stare, Motiv) VALUES (%s, %s, %s, %s, 'L', %s)",
                   (sid, head["An"], head["Luna"], head["Revizie"] + 1, reason))
    return cursor.lastrowid


def read(cursor, sid, id_stat):
    head = header(cursor, sid, id_stat)
    cursor.execute("SELECT r.*, d.Tip, d.Criteriu, d.SumaSupliment, k.Nivel, k.Litera FROM BurseStat_Randuri r "
                   "JOIN BurseStat_Drepturi d ON d.IdDrept = r.IdDrept LEFT JOIN BurseStat_Clase k ON k.IdClasa = r.IdClasa "
                   "WHERE r.IdStat = %s ORDER BY k.Nivel, k.Litera, r.NumeElev, d.Tip, r.IdRand", (id_stat,))
    rows = [{"idRand": row["IdRand"], "idElev": row["IdElev"], "idClasa": row["IdClasa"], "idEditie": row["IdEditie"], "nivel": row["Nivel"], "litera": row["Litera"] or "",
             "elev": row["NumeElev"], "titular": row["NumeTitular"] or "", "iban": row["IBAN"] or "", "plata": row["Plata"] or "",
             "tip": row["Tip"], "criteriu": row["Criteriu"] or "", "supliment": row["SumaSupliment"] is not None,
             "cuantum": float(row["Cuantum"]), "nzl": row["NZL"], "nzv": row["NZV"],
             "suma": None if row["Suma"] is None else float(row["Suma"]), "motiv": row["Motiv"] or "",
             "preluat": row["IdBursa"] is not None}
            for row in cursor.fetchall()]
    return {"idStat": head["IdStat"], "an": head["An"], "luna": head["Luna"], "revizie": head["Revizie"], "stare": head["Stare"],
            "motiv": head["Motiv"] or "", "validatDe": head["ValidatDe"] or "",
            "validatLa": head["ValidatLa"].isoformat() if head["ValidatLa"] else None, "ultima": latest(cursor, head), "randuri": rows}
