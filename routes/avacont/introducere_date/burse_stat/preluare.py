"""
Taking validated statements into «Burse» (slice BRS0-02): one Burse_Copii row per position paid by transfer, in the accounting
month the accountant chooses. The notes, the payment and the OP numbers are made afterwards on the «Burse» page, as for an import.

Each position gets one action: «nou» (a new row), «legat» (the same row is already there, typed or imported: it is linked, not
added), «conflict» (the month already has a row of this child and kind with another amount: nothing is written for it) or
«problema» (data missing). Cash positions are not taken over; they are only totalled.
"""
from decimal import Decimal

from ..burse import burse_import, burse_reguli
from . import reguli, stat
from .reguli import StatEroare

_EXPLANATIONS = {reguli.MERIT: "merit", reguli.TEHNOLOGICA: "tehnologica", reguli.MAME: "mame minore"}


def explanation(row):
    base = (row["Criteriu"] or "sociala") if row["Tip"] == reguli.SOCIAL else _EXPLANATIONS[row["Tip"]]
    return ("supliment " + base if row["SumaSupliment"] is not None else base)[:255]


def _positions(cursor, sid, ids, lock):
    result = []
    for id_stat in ids:
        head = stat.header(cursor, sid, id_stat, lock=lock)
        if head["Stare"] != "V" or not stat.latest(cursor, head):
            raise StatEroare("Se preia numai ultima variantă validată a unei luni.", 409)
        cursor.execute("SELECT r.*, d.Tip, d.Criteriu, d.SumaSupliment, e.IdBanca, b.Banca FROM BurseStat_Randuri r "
                       "JOIN BurseStat_Drepturi d ON d.IdDrept = r.IdDrept JOIN BurseStat_Elevi e ON e.IdElev = r.IdElev "
                       "LEFT JOIN Burse_Banci b ON b.IdBanca = e.IdBanca WHERE r.IdStat = %s ORDER BY r.NumeElev, r.IdRand"
                       + (" FOR UPDATE" if lock else ""), (id_stat,))
        for row in cursor.fetchall():
            row["An"], row["Luna"] = head["An"], head["Luna"]
            result.append(row)
    return result


def _existing(cursor, sid, an, luna):
    """The unlinked rows of the accounting month, by (CNP, child, explanation)."""
    cursor.execute("SELECT c.IdBursa, c.CNP, c.NumeCopil, c.Explicatie, c.Suma FROM Burse_Copii c JOIN Burse_Luni l ON l.IdLuna = c.IdLuna "
                   "WHERE l.IdSubunitate = %s AND l.An = %s AND l.Luna = %s "
                   "AND NOT EXISTS (SELECT 1 FROM BurseStat_Randuri r WHERE r.IdBursa = c.IdBursa) ORDER BY c.IdBursa", (sid, an, luna))
    result = {}
    for row in cursor.fetchall():
        key = (row["CNP"], reguli.nume_normal(row["NumeCopil"]), reguli.nume_normal(row["Explicatie"]))
        result.setdefault(key, []).append(row)
    return result


def plan(cursor, sid, ids, an, luna, lock=False):
    """What would happen to every position of these statements."""
    existing = _existing(cursor, sid, an, luna)
    items, transfer, cash, done = [], Decimal("0"), Decimal("0"), 0
    for row in _positions(cursor, sid, ids, lock):
        if row["IdBursa"] is not None:
            done += 1
            continue
        amount = row["Suma"]
        if amount is None or amount <= 0:
            continue
        note = explanation(row)
        item = {"row": row, "explicatie": note, "actiune": "nou", "motiv": "", "idbursa": None}
        if row["Plata"] == "N":
            cash += amount
            item["actiune"], item["motiv"] = "numerar", "Se plătește în numerar."
        else:
            missing = []
            if row["Plata"] != "V":
                missing.append("modul de plată")
            if not row["NumeTitular"]:
                missing.append("titularul")
            if burse_reguli.motiv_cnp(row["CNPTitular"] or ""):
                missing.append("CNP-ul titularului")
            if burse_reguli.motiv_iban(row["IBAN"] or ""):
                missing.append("IBAN-ul")
            if row["IdBanca"] is None:
                missing.append("banca")
            if missing:
                item["actiune"], item["motiv"] = "problema", "Lipsește " + ", ".join(missing) + " (completați la elev și faceți o revizie nouă)."
            else:
                key = (row["CNPTitular"], reguli.nume_normal(row["NumeElev"]), reguli.nume_normal(note))
                candidates = existing.get(key, [])
                equal = [c for c in candidates if c["Suma"] == amount]
                if equal:
                    item["actiune"], item["idbursa"] = "legat", equal[0]["IdBursa"]
                    item["motiv"] = "Rândul există deja în «Burse»; se leagă, nu se mai adaugă."
                    candidates.remove(equal[0])
                elif candidates:
                    item["actiune"] = "conflict"
                    item["motiv"] = "În «Burse» luna are deja %s lei pentru acest copil și tip." % ", ".join(str(c["Suma"]) for c in candidates)
            if item["actiune"] in ("nou", "legat"):
                transfer += amount
        items.append(item)
    return items, transfer, cash, done


def wire(items, transfer, cash, done):
    return {"randuri": [{"idRand": i["row"]["IdRand"], "an": i["row"]["An"], "luna": i["row"]["Luna"], "elev": i["row"]["NumeElev"],
                         "titular": i["row"]["NumeTitular"] or "", "banca": i["row"]["Banca"] or "", "suma": float(i["row"]["Suma"]),
                         "explicatie": i["explicatie"], "actiune": i["actiune"], "motiv": i["motiv"]} for i in items],
            "totalVirament": float(transfer), "totalNumerar": float(cash), "dejaPreluate": done}


def commit(cursor, sid, ids, an, luna, expected):
    """Writes what the preview showed. Refused when the total changed since."""
    items, transfer, cash, done = plan(cursor, sid, ids, an, luna, lock=True)
    if Decimal(str(expected)).quantize(Decimal("0.01")) != transfer.quantize(Decimal("0.01")):
        raise StatEroare("Datele s-au schimbat de la previzualizare. Refaceți previzualizarea.", 409)
    ready = [i for i in items if i["actiune"] in ("nou", "legat")]
    if not ready:
        raise StatEroare("Nu există nicio poziție de preluat.")
    id_luna, _ = burse_import._luna(cursor, sid, an, luna)
    number = {}
    added = linked = 0
    for item in ready:
        row = item["row"]
        if item["actiune"] == "nou":
            bank = row["IdBanca"]
            if bank not in number:
                cursor.execute("SELECT COALESCE(MAX(NrCrt), 0) AS N FROM Burse_Copii WHERE IdLuna = %s AND IdBanca = %s", (id_luna, bank))
                number[bank] = cursor.fetchone()["N"]
            number[bank] += 1
            fingerprint = burse_reguli.amprenta(row["CNPTitular"], row["NumeElev"], row["IBAN"], row["Suma"], item["explicatie"])
            cursor.execute("INSERT INTO Burse_Copii (IdLuna, IdBanca, NrCrt, NumeCopil, NumeTitular, ContIBAN, CNP, Suma, Explicatie, AmprentaRand) "
                           "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                           (id_luna, bank, number[bank], row["NumeElev"], row["NumeTitular"], row["IBAN"], row["CNPTitular"], row["Suma"],
                            item["explicatie"], fingerprint))
            item["idbursa"] = cursor.lastrowid
            added += 1
        else:
            linked += 1
        cursor.execute("UPDATE BurseStat_Randuri SET IdBursa = %s WHERE IdRand = %s", (item["idbursa"], row["IdRand"]))
    return {"adaugate": added, "legate": linked, "ramase": len(items) - len(ready)}
