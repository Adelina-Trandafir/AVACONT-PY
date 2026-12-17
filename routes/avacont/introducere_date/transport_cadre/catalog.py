"""Tarife CJ Prahova, cu matrice de bază și diferențe pe produs."""

import json

from utils.database import COMMON_DB


PRAHOVA = 29
PRODUCTS = {"bilet": "Bilet", "lunar-L-V": "Abonament lunar L–V", "lunar-L-S": "Abonament lunar L–S",
            "lunar-L-D": "Abonament lunar L–D", "saptamanal-L-V": "Abonament săptămânal L–V",
            "saptamanal-L-S": "Abonament săptămânal L–S", "saptamanal-L-D": "Abonament săptămânal L–D"}


class NavetaError(ValueError):
    def __init__(self, p_message, p_status=400):
        super().__init__(p_message)
        self.status = p_status


def routes(p_cursor, p_month):
    p_cursor.execute(
        f"SELECT t.REVIZIE AS revizie, t.GRUPA AS grupa, t.COD_TRASEU AS cod, t.DENUMIRE AS denumire "
        f"FROM {COMMON_DB}.NAVETA_TRASEE t WHERE t.JUDET = %s AND t.LUNA = %s "
        f"AND t.REVIZIE = (SELECT MAX(REVIZIE) FROM {COMMON_DB}.NAVETA_PUBLICATII WHERE JUDET = %s AND LUNA = %s) "
        "ORDER BY t.DENUMIRE, t.GRUPA, t.COD_TRASEU", (PRAHOVA, p_month, PRAHOVA, p_month))
    return p_cursor.fetchall()


def route(p_cursor, p_month, p_edition, p_group, p_code):
    p_cursor.execute(
        f"SELECT t.PRODUSE_JSON, s.STATII_JSON, p.SURSA FROM {COMMON_DB}.NAVETA_TRASEE t "
        f"JOIN {COMMON_DB}.NAVETA_STATII s ON s.ID = t.ID_STATII "
        f"JOIN {COMMON_DB}.NAVETA_PUBLICATII p ON (p.JUDET,p.LUNA,p.REVIZIE) = (t.JUDET,t.LUNA,t.REVIZIE) "
        "WHERE t.JUDET = %s AND t.LUNA = %s AND t.REVIZIE = %s AND t.GRUPA = %s AND t.COD_TRASEU = %s",
        (PRAHOVA, p_month, p_edition, p_group, p_code))
    row = p_cursor.fetchone()
    if row is None:
        raise NavetaError("Traseul nu există în publicația aleasă.", 404)
    return json.loads(row["STATII_JSON"]), json.loads(row["PRODUSE_JSON"]), row["SURSA"]


def publications(p_cursor):
    """The months that have published tariffs, newest first (SLICE-SC01-07)."""
    p_cursor.execute(f"SELECT DISTINCT YEAR(LUNA) AS an, MONTH(LUNA) AS luna FROM {COMMON_DB}.NAVETA_PUBLICATII "
                     "WHERE JUDET = %s ORDER BY an DESC, luna DESC", (PRAHOVA,))
    return p_cursor.fetchall()


def route_tariffs(p_cursor, p_month, p_edition, p_group, p_code):
    """Every segment of a route with its price (bani) per product, in the station order of the publication."""
    stations, products, _ = route(p_cursor, p_month, p_edition, p_group, p_code)
    count = len(stations)
    keys = [key for key in PRODUCTS if key in products]
    columns = []
    for key in keys:
        values = matrix(p_cursor, products[key]["matrice"])
        if len(values) != count * (count - 1) // 2:
            raise RuntimeError("Numărul tarifelor diferă de numărul segmentelor traseului")
        columns.append(values)
    # The same order as the matrix: every station with each of the stations after it.
    pairs = [(low, high) for low in range(count) for high in range(low + 1, count)]
    return {"produse": keys,
            "segmente": [{"plecare": stations[low], "sosire": stations[high], "preturi": [column[index] for column in columns]}
                         for index, (low, high) in enumerate(pairs)]}


def matrix(p_cursor, p_id):
    layers, seen = [], set()
    while p_id is not None:
        if p_id in seen:
            raise RuntimeError("Referință circulară în catalogul de navetă")
        seen.add(p_id)
        p_cursor.execute(f"SELECT ID_BAZA, VALORI_JSON FROM {COMMON_DB}.NAVETA_MATRICE WHERE ID = %s", (p_id,))
        row = p_cursor.fetchone()
        if row is None:
            raise RuntimeError("Lipsește matricea de tarif din catalogul de navetă")
        layers.append(json.loads(row["VALORI_JSON"]))
        p_id = row["ID_BAZA"]
    values = layers.pop()
    for layer in reversed(layers):
        for start, prices in layer:
            values[start:start + len(prices)] = prices
    return values


def station_names(p_cursor, p_month):
    """SLICE-SC01-13. Every station name of the newest publication of the month, once, in alphabetical order."""
    p_cursor.execute(
        f"SELECT DISTINCT s.STATII_JSON FROM {COMMON_DB}.NAVETA_TRASEE t "
        f"JOIN {COMMON_DB}.NAVETA_STATII s ON s.ID = t.ID_STATII WHERE t.JUDET = %s AND t.LUNA = %s "
        f"AND t.REVIZIE = (SELECT MAX(REVIZIE) FROM {COMMON_DB}.NAVETA_PUBLICATII WHERE JUDET = %s AND LUNA = %s)",
        (PRAHOVA, p_month, PRAHOVA, p_month))
    names = set()
    for row in p_cursor.fetchall():
        names.update(json.loads(row["STATII_JSON"]))
    return sorted(names, key=str.casefold)


def shortest(p_cursor, p_month, p_from, p_to, p_product):
    """SLICE-SC01-13. The route of the newest publication that links two stations at the lowest price of a product.

    The catalog has prices, not kilometres: the price of the segment stands for its distance (operator, 15.12.2026).
    On a tie the route with fewer stations between the two wins, then the lower code.
    """
    if p_product not in PRODUCTS or p_from == p_to:
        raise NavetaError("Alegeți un produs și două localități diferite.")
    p_cursor.execute(
        f"SELECT t.REVIZIE, t.GRUPA, t.COD_TRASEU, t.DENUMIRE, s.STATII_JSON, t.PRODUSE_JSON "
        f"FROM {COMMON_DB}.NAVETA_TRASEE t JOIN {COMMON_DB}.NAVETA_STATII s ON s.ID = t.ID_STATII "
        f"WHERE t.JUDET = %s AND t.LUNA = %s "
        f"AND t.REVIZIE = (SELECT MAX(REVIZIE) FROM {COMMON_DB}.NAVETA_PUBLICATII WHERE JUDET = %s AND LUNA = %s) "
        "ORDER BY t.COD_TRASEU, t.GRUPA", (PRAHOVA, p_month, PRAHOVA, p_month))
    best, best_key = None, None
    for row in p_cursor.fetchall():
        stations = json.loads(row["STATII_JSON"])
        products = json.loads(row["PRODUSE_JSON"])
        if p_from not in stations or p_to not in stations or p_product not in products:
            continue
        count = len(stations)
        values = matrix(p_cursor, products[p_product]["matrice"])
        if len(values) != count * (count - 1) // 2:
            raise RuntimeError("Numărul tarifelor diferă de numărul segmentelor traseului")
        for start in (i + 1 for i, name in enumerate(stations) if name == p_from):
            for end in (i + 1 for i, name in enumerate(stations) if name == p_to):
                low, high = sorted((start, end))
                value = values[(low - 1) * (2 * count - low) // 2 + high - low - 1]
                if value is None:
                    continue
                key = (value, high - low, row["COD_TRASEU"])
                if best_key is None or key < best_key:
                    best_key = key
                    best = {"revizie": row["REVIZIE"], "grupa": row["GRUPA"], "cod": row["COD_TRASEU"],
                            "denumire": row["DENUMIRE"], "produs": p_product, "plecare": start, "sosire": end}
    if best is None:
        raise NavetaError("Nu există în catalog un traseu cu tarif între cele două localități pentru produsul ales.", 404)
    return {"selectie": best, "tarif": quote(p_cursor, p_month, best)}


def quote(p_cursor, p_month, p_selection):
    edition, group, code = p_selection["revizie"], p_selection["grupa"], p_selection["cod"]
    product_key, start, end = p_selection["produs"], p_selection["plecare"], p_selection["sosire"]
    stations, products, source = route(p_cursor, p_month, edition, group, code)
    product = products.get(product_key)
    count = len(stations)
    if product_key not in PRODUCTS or product is None or start == end or not (1 <= start <= count and 1 <= end <= count):
        raise NavetaError("Alegeți un produs și două stații diferite din același traseu.")
    low, high = sorted((start, end))
    index = (low - 1) * (2 * count - low) // 2 + high - low - 1
    values = matrix(p_cursor, product["matrice"])
    if len(values) != count * (count - 1) // 2:
        raise RuntimeError("Numărul tarifelor diferă de numărul segmentelor traseului")
    value = values[index]
    if value is None:
        raise NavetaError("Publicația nu conține un tarif pentru segmentul ales.", 404)
    page = next((entry["pagina"] for entry in product["paginiPdf"]
                 if entry["plecare"][0] <= start <= entry["plecare"][1]
                 and entry["sosire"][0] <= end <= entry["sosire"][1]), product["paginaTraseu"])
    return {"bani": value, "matrice": product["matrice"], "pdf": product["pdf"], "pagina": page, "sursa": source,
            "statiePlecare": stations[start - 1], "statieSosire": stations[end - 1], "zile": product["zile"]}
