"""Validarea datelor și a sumelor de navetă la salvare, HG 569/2015 art. 7."""

from calendar import monthrange
from decimal import Decimal, ROUND_HALF_UP

from . import catalog
from .catalog import NavetaError


MODES = {"abonament", "tren", "tren-alternativ", "bilet", "auto"}
TICKET_REASONS = {"fara-abonament", "mai-multe-mijloace", "mai-multe-unitati"}


def integer(p_data, p_key, p_min, p_max):
    value = p_data.get(p_key)
    if type(value) is not int or not p_min <= value <= p_max:
        raise NavetaError(f"Valoare nevalidă pentru {p_key}.")
    return value


def required_text(p_data, p_key, p_max):
    value = p_data.get(p_key)
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= p_max:
        raise NavetaError(f"Completați câmpul {p_key} (maximum {p_max} caractere).")
    return value.strip()


def selection(p_data):
    return {"revizie": integer(p_data, "revizie", 1, 2147483647), "grupa": integer(p_data, "grupa", 1, 65535),
            "cod": required_text(p_data, "cod", 32), "produs": required_text(p_data, "produs", 35),
            "plecare": integer(p_data, "plecare", 1, 65535), "sosire": integer(p_data, "sosire", 1, 65535)}


def presence(p_cursor, p_month, p_rows):
    people = {}
    days_in_month = monthrange(p_month.year, p_month.month)[1]
    for row in p_rows:
        person_id = integer(row, "idOm", 1, 2147483647)
        if person_id in people:
            raise NavetaError("O persoană poate avea un singur pontaj pe lună și subunitate.")
        working = integer(row, "zileProgram", 1, days_in_month)
        active = integer(row, "zilePrezente", 0, working)
        leave = integer(row, "zileConcediu", 0, working)
        suspended = integer(row, "zileSuspendate", 0, working)
        if active + leave + suspended > working:
            raise NavetaError("Prezența, concediul și suspendarea depășesc zilele din program.")
        people[person_id] = {"idOm": person_id, "zileProgram": working, "zilePrezente": active,
                             "zileConcediu": leave, "zileSuspendate": suspended}
    if people:
        placeholders = ",".join(["%s"] * len(people))
        p_cursor.execute(f"SELECT IdOm, Nume FROM Persoane WHERE IdOm IN ({placeholders})", tuple(people))
        names = {row["IdOm"]: row["Nume"] for row in p_cursor.fetchall()}
        if len(names) != len(people):
            raise NavetaError("O persoană din pontaj nu mai există în nomenclator.", 409)
        for person_id, row in people.items():
            row["nume"] = names[person_id]
    return people


def expenses(p_cursor, p_month, p_people, p_rows):
    result = []
    documents = set()
    for row in p_rows:
        person_id = integer(row, "idOm", 1, 2147483647)
        person = p_people.get(person_id)
        if person is None:
            raise NavetaError("Completați pontajul beneficiarului înainte de decont.")
        mode = required_text(row, "mod", 20)
        if mode not in MODES:
            raise NavetaError("Tipul de decont este nevalid.")
        document = required_text(row, "document", 200)
        itinerary = required_text(row, "ruta", 250)
        # A document can cover several legs. Reject entering the same leg twice.
        key = (person_id, mode, document.casefold(), itinerary.casefold())
        if key in documents:
            raise NavetaError(f"Documentul {document} este introdus de două ori pe aceeași rută.")
        documents.add(key)
        days = integer(row, "zile", 1, person["zilePrezente"])
        paid = integer(row, "documentBani", 1, 1000000000)
        other = integer(row, "referintaBani", 0, 1000000000)
        reason = row.get("motivBilet") or ""
        eligible = row.get("autoEligibil") is True
        reference_document = str(row.get("documentReferinta") or "").strip()
        if len(reference_document) > 200:
            raise NavetaError("Documentul de referință poate avea cel mult 200 de caractere.")
        reference = row.get("catalog")
        if reference is not None and not isinstance(reference, dict):
            raise NavetaError("Referința la catalog este nevalidă.")
        selected = selection(reference) if reference is not None else None
        tariff = catalog.quote(p_cursor, p_month, selected) if selected is not None else None
        period = integer(row, "zileBaza", days, person["zileProgram"]) if mode != "bilet" else 0
        basis = paid
        if mode == "bilet":
            if reason not in TICKET_REASONS:
                raise NavetaError("Alegeți motivul legal pentru decontarea biletelor zilnice.")
        elif mode == "tren-alternativ":
            if not other or not reference_document:
                raise NavetaError("Pentru tren alternativ indicați plafonul de clasa a II-a și sursa lui.")
            basis = min(paid, other)
        elif mode == "auto":
            if not eligible or not reference_document:
                raise NavetaError("Confirmați eligibilitatea autoturismului și indicați dovada valorii abonamentului.")
            if selected is not None and selected["produs"] == "bilet":
                raise NavetaError("Autoturismul folosește un abonament ca referință.")
            basis = tariff["bani"] if tariff is not None else other
            if not basis:
                raise NavetaError("Indicați valoarea abonamentului de referință pentru autoturism.")
        amount = paid if mode == "bilet" else int((Decimal(basis) * days / period).quantize(Decimal(1), ROUND_HALF_UP))
        if mode == "auto" and paid < amount:
            raise NavetaError("Bonurile de carburant nu acoperă decontul calculat după abonament.")
        result.append({"idOm": person_id, "mod": mode, "ruta": itinerary, "document": document, "zile": days,
                       "zileBaza": period, "documentBani": paid, "referintaBani": other, "motivBilet": reason,
                       "autoEligibil": eligible, "documentReferinta": reference_document, "catalog": selected,
                       "tarif": tariff, "bazaBani": basis, "sumaBani": amount})
    return result
