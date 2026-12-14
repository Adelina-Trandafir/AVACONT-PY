"""
The national register of the scholarship values with history (slice BRS0-03; SC01-13 plan, section 5.1): AVACONT_COMUN.BURSE_EDITII
and BURSE_VALORI. It is only read here: an edition is published by the operator, with a script.

The edition of a month is the one that covers the whole month. A correction (same first day, it names the corrected edition as the
previous one) replaces the corrected one. A month that two editions touch, or that none covers, is not guessed: the positions of
that month are blocked.
"""
from utils.database import COMMON_DB

from . import reguli


def load(cursor):
    """Every edition, oldest first, each with its values: [{..., "valori": {Cod: Decimal}, "linii": [rows]}]."""
    cursor.execute(f"SELECT IdEditie, IdEditieAnterioara, DeLa, PanaLa, DataAct, VersiuneMetoda, Descriere, CreatedAt "
                   f"FROM {COMMON_DB}.BURSE_EDITII ORDER BY DeLa, IdEditie")
    editions = cursor.fetchall()
    cursor.execute(f"SELECT IdEditie, Cod, Valoare, Unitate, Act, Articol, Sursa FROM {COMMON_DB}.BURSE_VALORI ORDER BY IdEditie, IdValoare")
    lines = {}
    for row in cursor.fetchall():
        lines.setdefault(row["IdEditie"], []).append(row)
    for edition in editions:
        edition["linii"] = lines.get(edition["IdEditie"], [])
        edition["valori"] = {row["Cod"]: row["Valoare"] for row in edition["linii"]}
    return editions


def pentru_luna(editions, an, luna):
    """(edition, "") of the month, or (None, why)."""
    first, last = reguli.capete_luna(an, luna)
    touching = [e for e in editions if e["DeLa"] <= last and (e["PanaLa"] is None or e["PanaLa"] >= first)]
    replaced = {e["IdEditieAnterioara"] for e in touching
                for old in touching if e["IdEditieAnterioara"] == old["IdEditie"] and e["DeLa"] <= old["DeLa"]}
    current = [e for e in touching if e["IdEditie"] not in replaced]
    if not current:
        return None, "Nu există o ediție a valorilor pentru această lună."
    if len(current) > 1:
        return None, "Luna intersectează două ediții ale valorilor; regula de trecere nu este stabilită."
    edition = current[0]
    if edition["DeLa"] > first or (edition["PanaLa"] is not None and edition["PanaLa"] < last):
        return None, "Ediția valorilor nu acoperă toată luna."
    return edition, ""


def _iso(value):
    return value.isoformat() if value is not None else None


def wire(editions, an, luna):
    chosen, reason = pentru_luna(editions, an, luna)
    return {"an": an, "luna": luna, "aplicabila": chosen["IdEditie"] if chosen else None, "motiv": reason,
            "editii": [{"idEditie": e["IdEditie"], "idAnterioara": e["IdEditieAnterioara"], "dela": _iso(e["DeLa"]),
                        "panala": _iso(e["PanaLa"]), "dataAct": _iso(e["DataAct"]), "metoda": e["VersiuneMetoda"],
                        "descriere": e["Descriere"], "publicat": _iso(e["CreatedAt"]),
                        "valori": [{"cod": v["Cod"], "valoare": float(v["Valoare"]), "unitate": v["Unitate"], "act": v["Act"],
                                    "articol": v["Articol"], "sursa": v["Sursa"]} for v in e["linii"]]}
                       for e in editions]}
