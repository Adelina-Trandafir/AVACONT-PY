"""Validarea datelor și a sumelor de navetă la salvare, HG 569/2015 art. 7 (SLICE-SC01-05)."""

from decimal import Decimal, ROUND_HALF_UP

from . import calendar_work, catalog
from .catalog import NavetaError


MODES = {"abonament", "tren", "tren-alternativ", "bilet", "auto"}
SUBSCRIPTIONS = {"abonament", "tren", "tren-alternativ"}
TICKET_REASONS = {"fara-abonament", "mai-multe-mijloace", "mai-multe-unitati"}
MONTHLY, WEEKLY = "L", "S"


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
            "plecare": integer(p_data, "plecare", 1, 32767), "sosire": integer(p_data, "sosire", 1, 32767)}


def is_monthly(p_expense):
    """O singură astfel de linie pe om și lună: abonamentul lunar sau decontul cu autoturismul."""
    return p_expense["mod"] == "auto" or p_expense["perioada"] == MONTHLY


def presence(p_cursor, p_month, p_rows):
    ids = [integer(row, "idOm", 1, 2147483647) for row in p_rows]
    if len(set(ids)) != len(ids):
        raise NavetaError("O persoană poate avea un singur pontaj pe lună și subunitate.")
    people = {}
    if not ids:
        return people
    marks = ",".join(["%s"] * len(ids))
    p_cursor.execute(f"SELECT IdOm, Nume, CNP FROM Persoane WHERE IdOm IN ({marks})", tuple(ids))
    found = {row["IdOm"]: row for row in p_cursor.fetchall()}
    if len(found) != len(ids):
        raise NavetaError("O persoană din pontaj nu mai există în nomenclator.", 409)
    month_days = calendar_work.month_calendar(p_cursor, p_month)
    if not month_days["descarcat"]:
        raise NavetaError(calendar_work.missing_text(p_month.year), 409)
    for person_id, row in zip(ids, p_rows):
        name = found[person_id]["Nume"]
        asked = row.get("zileProgram")
        if type(asked) is int and asked > month_days["maxim"]:
            raise NavetaError(f"{name}: zilele din program pot fi cel mult {month_days['maxim']} în această lună.")
        try:
            working = integer(row, "zileProgram", 1, month_days["maxim"])
            active = integer(row, "zilePrezente", 0, working)
            leave = integer(row, "zileConcediu", 0, working)
            suspended = integer(row, "zileSuspendate", 0, working)
        except NavetaError:
            raise NavetaError(f"{name}: zilele din pontaj nu sunt valide.")
        if active + leave + suspended > working:
            raise NavetaError(f"{name}: prezența, concediul și suspendarea depășesc zilele din program.")
        people[person_id] = {"idOm": person_id, "nume": name, "cnp": found[person_id]["CNP"], "zileProgram": working,
                             "zilePrezente": active, "zileConcediu": leave, "zileSuspendate": suspended}
    return people


def expenses(p_cursor, p_month, p_people, p_rows):
    result = []
    documents = set()
    monthly = set()
    for row in p_rows:
        person_id = integer(row, "idOm", 1, 2147483647)
        person = p_people.get(person_id)
        if person is None:
            raise NavetaError("Completați pontajul beneficiarului înainte de decont.")
        item = _expense(p_cursor, p_month, person, row)
        # A document can cover several legs. Reject entering the same leg twice.
        key = (person_id, item["mod"], item["document"].casefold(), item["ruta"].casefold())
        if key in documents:
            raise NavetaError(f"{person['nume']}: documentul {item['document']} este introdus de două ori pe aceeași rută.")
        documents.add(key)
        if is_monthly(item):
            if person_id in monthly:
                raise NavetaError(f"{person['nume']} are deja un abonament lunar (sau un decont cu autoturismul) în această lună. "
                                  "Nu se poate adăuga al doilea.")
            monthly.add(person_id)
        result.append(item)
    return result


def _expense(p_cursor, p_month, p_person, p_row):
    document = required_text(p_row, "document", 200)
    label = f"{p_person['nume']}, documentul {document}"

    def fail(p_message):
        raise NavetaError(f"{label}: {p_message}")

    expense_id = integer(p_row, "idDecont", 0, 2147483647)
    mode = required_text(p_row, "mod", 20)
    if mode not in MODES:
        fail("tipul de decont este nevalid.")
    itinerary = required_text(p_row, "ruta", 250)
    reference = p_row.get("catalog")
    if reference is not None and not isinstance(reference, dict):
        fail("referința la catalog este nevalidă.")
    selected = selection(reference) if reference is not None else None
    tariff = catalog.quote(p_cursor, p_month, selected) if selected is not None else None
    product = selected["produs"] if selected is not None else ""
    if selected is not None and (mode == "bilet") != (product == "bilet"):
        fail("tariful din catalog nu se potrivește cu tipul de decont.")
    kind = ""
    if mode in SUBSCRIPTIONS:
        kind = p_row.get("perioada")
        if kind not in (MONTHLY, WEEKLY):
            fail("alegeți dacă abonamentul este lunar sau săptămânal.")
        if selected is not None and kind != (MONTHLY if product.startswith("lunar") else WEEKLY):
            fail("perioada abonamentului diferă de tariful ales din catalog.")
    days = p_row.get("zile")
    if type(days) is not int or not 1 <= days <= p_person["zilePrezente"]:
        fail(f"zilele de navetă trebuie să fie între 1 și {p_person['zilePrezente']} (zilele de prezență din pontaj).")
    paid = integer(p_row, "documentBani", 1, 1000000000)
    other = integer(p_row, "referintaBani", 0, 1000000000)
    reason = p_row.get("motivBilet") or ""
    eligible = p_row.get("autoEligibil") is True
    reference_document = str(p_row.get("documentReferinta") or "").strip()
    if len(reference_document) > 200:
        fail("documentul de referință poate avea cel mult 200 de caractere.")

    if mode == "bilet":
        period = 0
    elif mode == "auto" and product.startswith("saptamanal"):
        # A weekly subscription as reference covers its own number of days (5, 6 or 7), from the catalogue.
        period = tariff["zile"]
        if not period:
            fail("catalogul nu spune câte zile are abonamentul săptămânal ales.")
    else:
        period = p_row.get("zileBaza")
        if type(period) is not int or not days <= period <= p_person["zileProgram"]:
            fail(f"zilele de bază trebuie să fie între {days} și {p_person['zileProgram']} (zilele din program).")

    basis = paid
    if mode == "bilet":
        if reason not in TICKET_REASONS:
            fail("alegeți motivul legal pentru decontarea biletelor zilnice.")
    elif mode == "tren-alternativ":
        if not other or not reference_document:
            fail("indicați plafonul de clasa a II-a și sursa lui.")
        basis = min(paid, other)
    elif mode == "auto":
        if not eligible or not reference_document:
            fail("confirmați eligibilitatea autoturismului și indicați dovada valorii abonamentului.")
        basis = tariff["bani"] if tariff is not None else other
        if not basis:
            fail("indicați valoarea abonamentului de referință.")
    amount = paid if mode == "bilet" else int((Decimal(basis) * days / period).quantize(Decimal(1), ROUND_HALF_UP))
    if mode == "auto" and paid < amount:
        fail("bonurile de carburant nu acoperă decontul calculat după abonament.")
    return {"idDecont": expense_id, "idOm": p_person["idOm"], "mod": mode, "perioada": kind, "ruta": itinerary,
            "document": document, "zile": days, "zileBaza": period, "documentBani": paid, "referintaBani": other,
            "motivBilet": reason if mode == "bilet" else "", "autoEligibil": mode == "auto" and eligible,
            "documentReferinta": reference_document, "catalog": selected, "tarif": tariff, "bazaBani": basis,
            "sumaBani": amount}
