"""SLICE-SC01-09. Builds a month of tariffs from the downloaded PDFs and publishes it into AVACONT_COMUN.

The route files have the shape of Surse/TRANSPORT/date-kbot (one JSON per route, stations once, prices in bani above the
diagonal) and the same rules as PYTHON/scripts/naveta_catalog_sql.py: stations and matrices are stored once by the hash of
their content, a later month stores only the values that changed against the latest earlier month, a month is one
publication with a hash of its whole content. The difference: this module writes straight into the database, in ONE
transaction, and the publication appears only when every route of the month is in.
"""

import hashlib
import json
import re
from datetime import date

from utils.database import COMMON_DB

from . import catalog, tarife_pdf, tarife_site

# Product types stored, and the short name each has in the catalog (the same as the SQL generator).
PRODUCT_TYPES = {"bilet": "bilet", "abonamentLunar": "lunar", "abonamentSaptamanal": "saptamanal"}
LOCK_NAME = "kbot_naveta_catalog"
_ORDER = [("bilet", None), ("abonamentLunar", "L-V"), ("abonamentLunar", "L-S"), ("abonamentLunar", "L-D"),
          ("abonamentSaptamanal", "L-V"), ("abonamentSaptamanal", "L-S"), ("abonamentSaptamanal", "L-D")]
_FILE = re.compile(r"^G(\d+)_(Bilete|Abonament_(Lunar|Saptamanal)_(L[-_][VSD]))\.pdf$")  # L_D = L-D: typo on the site


class MonthImportError(ValueError):
    """The downloaded set is not complete or consistent; the text is for the operator."""


def compact(p_value):
    return json.dumps(p_value, ensure_ascii=False, separators=(",", ":"))


def digest(p_value):
    return hashlib.sha256(compact(p_value).encode("utf-8")).hexdigest()


def _product_of(p_name):
    found = _FILE.match(p_name)
    if found is None:
        return None
    if found.group(2) == "Bilete":
        return "bilet", None
    return ("abonamentLunar" if found.group(3) == "Lunar" else "abonamentSaptamanal"), found.group(4).replace("_", "-")


def read_month(p_folder, p_year, p_month, p_say, p_progress=None):
    """The routes of the month, in the shape of date-kbot, read from the PDFs under ``p_folder``."""
    label = tarife_site.month_label(p_year, p_month)
    month_text = f"{p_year:04d}-{p_month:02d}"
    group_folders = sorted(p_folder.glob("Grupa *"), key=lambda p_path: int(p_path.name.split()[1]))
    if not group_folders:
        raise MonthImportError("Nu există fișiere de tarife descărcate pentru această lună.")
    routes = []
    for done, group_folder in enumerate(group_folders, 1):
        group = int(group_folder.name.split()[1])
        tables = {}
        for pdf in sorted(group_folder.glob("*.pdf")):
            product = _product_of(pdf.name)
            if product is not None:
                tables[product] = (pdf, tarife_pdf.read_pdf(pdf))
        missing = [product for product in _ORDER if product not in tables]
        if missing:
            raise MonthImportError(f"Grupa {group} nu are toate cele 7 produse (lipsește {' '.join(filter(None, missing[0]))}).")
        base_tables = tables[_ORDER[0]][1]
        for index, base in enumerate(base_tables):
            products = []
            for key in _ORDER:
                pdf, product_tables = tables[key]
                if len(product_tables) != len(base_tables) or product_tables[index].code != base.code:
                    raise MonthImportError(f"Grupa {group}: fișierele nu conțin aceleași trasee, în aceeași ordine ({pdf.name}).")
                table = product_tables[index]
                if f"{table.month_name} {table.year}".casefold() != label.casefold():
                    raise MonthImportError(f"{pdf.name}, traseul {table.code}: tarifele sunt pentru {table.month_name} {table.year}, nu pentru {label}.")
                if table.name != base.name or table.stations != base.stations:
                    raise MonthImportError(f"Traseul {base.code} din grupa {group} are stații sau denumire diferite între fișiere ({pdf.name}).")
                if key[0] != "bilet" and table.days is None:
                    raise MonthImportError(f"{pdf.name}, traseul {table.code}: lipsește numărul de zile al abonamentului.")
                products.append({"tip": key[0], "regim": key[1], "zile": table.days,
                                 "tarifeBani": tarife_pdf.upper_triangle(table),
                                 "pdf": f"{label}/Grupa {group}/{pdf.name}", "paginaTraseu": table.first_page,
                                 "paginiPdf": table.tiles})
            routes.append({"luna": month_text, "grupa": group, "codTraseu": base.code, "denumireTraseu": base.name,
                           "statii": base.stations, "produse": products})
        p_say(f"Citit grupa {group}: {len(base_tables)} trasee.")
        if p_progress is not None:
            p_progress(done / len(group_folders))
    seen = set()
    for route in routes:
        key = (route["grupa"], route["codTraseu"])
        if key in seen:
            raise MonthImportError(f"Traseul {route['codTraseu']} apare de două ori în grupa {route['grupa']}.")
        seen.add(key)
    return routes


def has_publications(p_cursor):
    """True when the catalog holds at least one published month (of any county year)."""
    p_cursor.execute(f"SELECT 1 FROM {COMMON_DB}.NAVETA_PUBLICATII WHERE JUDET = %s LIMIT 1", (catalog.PRAHOVA,))
    return p_cursor.fetchone() is not None


def month_exists(p_cursor, p_month):
    p_cursor.execute(f"SELECT 1 FROM {COMMON_DB}.NAVETA_PUBLICATII WHERE JUDET = %s AND LUNA = %s LIMIT 1",
                     (catalog.PRAHOVA, p_month))
    return p_cursor.fetchone() is not None


def _changes(p_old, p_new):
    runs, current = [], None
    for index, (old, value) in enumerate(zip(p_old, p_new, strict=True)):
        if old == value:
            current = None
        else:
            if current is None:
                current = []
                runs.append([index, current])
            current.append(value)
    return runs


def _previous(p_cursor, p_month):
    """The latest earlier price per (group, route, stations, product): (matrix id, flat values)."""
    p_cursor.execute(
        f"SELECT t.GRUPA, t.COD_TRASEU, t.ID_STATII, t.PRODUSE_JSON FROM {COMMON_DB}.NAVETA_TRASEE t "
        f"JOIN (SELECT LUNA, MAX(REVIZIE) AS REVIZIE FROM {COMMON_DB}.NAVETA_PUBLICATII WHERE JUDET = %s AND LUNA < %s "
        "GROUP BY LUNA) m ON m.LUNA = t.LUNA AND m.REVIZIE = t.REVIZIE WHERE t.JUDET = %s ORDER BY t.LUNA",
        (catalog.PRAHOVA, p_month, catalog.PRAHOVA))
    previous = {}
    for row in p_cursor.fetchall():
        for key, product in json.loads(row["PRODUSE_JSON"]).items():
            previous[(row["GRUPA"], row["COD_TRASEU"], row["ID_STATII"], key)] = (
                product["matrice"], catalog.matrix(p_cursor, product["matrice"]))
    return previous


def _insert(p_cursor, p_table, p_columns, p_values):
    names = ", ".join(p_columns)
    marks = ", ".join(["%s"] * len(p_columns))
    p_cursor.execute(f"INSERT INTO {COMMON_DB}.{p_table} ({names}) VALUES ({marks}) "
                     f"ON DUPLICATE KEY UPDATE {p_columns[0]} = {p_columns[0]}", p_values)


def publish(p_cursor, p_routes, p_year, p_month, p_say, p_progress=None):
    """Writes the whole month. The caller commits (or rolls back) and holds the catalog lock."""
    month = date(p_year, p_month, 1)
    for route in p_routes:
        route["produse"] = [product for product in route["produse"] if product["tip"] in PRODUCT_TYPES]
    edition = digest([tarife_site.MAIN_PAGE, [digest(route) for route in p_routes]])
    revision = 1
    _insert(p_cursor, "NAVETA_PUBLICATII", ("JUDET", "LUNA", "REVIZIE", "SURSA", "CONTINUT_SHA256"),
            (catalog.PRAHOVA, month, revision, tarife_site.MAIN_PAGE, edition))
    previous = _previous(p_cursor, month)
    seen_stations, seen_matrices = set(), set()
    for number, route in enumerate(p_routes, 1):
        stations = route["statii"]
        station_id = digest(stations)
        if station_id not in seen_stations:
            _insert(p_cursor, "NAVETA_STATII", ("ID", "STATII_JSON"), (station_id, compact(stations)))
            seen_stations.add(station_id)
        route_key = (route["grupa"], route["codTraseu"])
        products = {}
        for product in route["produse"]:
            key = PRODUCT_TYPES[product["tip"]] + ("-" + product["regim"] if product["regim"] else "")
            rows = product["tarifeBani"]
            if [len(row) for row in rows] != list(range(len(stations) - 1, 0, -1)):
                raise MonthImportError(f"Geometrie nevalidă pentru traseul {route['codTraseu']}, produsul {key}.")
            values = [value for row in rows for value in row]
            matrix_id = digest([station_id, values])
            previous_key = (*route_key, station_id, key)
            if matrix_id not in seen_matrices:
                base, old = previous.get(previous_key, (None, None))
                data = values if base is None else _changes(old, values)
                _insert(p_cursor, "NAVETA_MATRICE", ("ID", "ID_BAZA", "VALORI_JSON"), (matrix_id, base, compact(data)))
                seen_matrices.add(matrix_id)
            previous[previous_key] = (matrix_id, values)
            products[key] = {"matrice": matrix_id, "zile": product["zile"], "pdf": product["pdf"],
                             "paginaTraseu": product["paginaTraseu"], "paginiPdf": product["paginiPdf"]}
        _insert(p_cursor, "NAVETA_TRASEE",
                ("JUDET", "LUNA", "REVIZIE", "GRUPA", "COD_TRASEU", "DENUMIRE", "ID_STATII", "PRODUSE_JSON"),
                (catalog.PRAHOVA, month, revision, *route_key, route["denumireTraseu"], station_id, compact(products)))
        if number % 25 == 0:
            p_say(f"Salvat {number} din {len(p_routes)} trasee.")
        if p_progress is not None:
            p_progress(number / len(p_routes))
