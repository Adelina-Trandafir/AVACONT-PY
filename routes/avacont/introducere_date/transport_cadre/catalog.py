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
