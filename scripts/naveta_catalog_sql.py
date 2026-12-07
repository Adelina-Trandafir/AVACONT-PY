"""SLICE-SC01-02. Pregătește fișiere SQL, fără conexiune la baza de date."""

import argparse
import hashlib
import json
from pathlib import Path


SOURCE = "https://cjph.ro/tarife-bilete-abonamente-lunare-si-abonamente-elevi/"
PRODUCTS = {"bilet": "bilet", "abonamentLunar": "lunar", "abonamentSaptamanal": "saptamanal"}


def compact(p_value):
    return json.dumps(p_value, ensure_ascii=False, separators=(",", ":"))


def digest(p_value):
    return hashlib.sha256(compact(p_value).encode("utf-8")).hexdigest()


def literal(p_value):
    if p_value is None:
        return "NULL"
    if isinstance(p_value, int):
        return str(p_value)
    return "'" + p_value.replace("'", "''") + "'"


def insert(p_file, p_table, p_columns, p_values, p_guard=True):
    values = ", ".join(literal(value) for value in p_values)
    source = f"SELECT {values} WHERE @NAVETA_CONTINUT_OK = 1" if p_guard else f"VALUES ({values})"
    p_file.write(f"INSERT INTO AVACONT_COMUN.{p_table} ({', '.join(p_columns)}) {source} "
                 f"ON DUPLICATE KEY UPDATE {p_columns[0]} = {p_columns[0]};\n")


def changes(p_old, p_new):
    runs = []
    current = None
    for index, (old, value) in enumerate(zip(p_old, p_new, strict=True)):
        if old == value:
            current = None
        else:
            if current is None:
                current = []
                runs.append([index, current])
            current.append(value)
    return runs


def read_json(p_path):
    return json.loads(p_path.read_text(encoding="utf-8-sig"))


def teacher_route(p_path):
    route = read_json(p_path)
    route["produse"] = [product for product in route["produse"] if product["tip"] in PRODUCTS]
    return route


def write_route(p_file, p_route, p_publication, p_seen_stations, p_seen_matrices, p_previous):
    stations = p_route["statii"]
    station_id = digest(stations)
    if station_id not in p_seen_stations:
        insert(p_file, "NAVETA_STATII", ("ID", "STATII_JSON"), (station_id, compact(stations)))
        p_seen_stations.add(station_id)
    products = {}
    route_key = (p_route["grupa"], p_route["codTraseu"])
    for product in p_route["produse"]:
        product_type = PRODUCTS.get(product["tip"])
        if product_type is None:
            continue
        key = product_type + ("-" + product["regim"] if product["regim"] else "")
        rows = product["tarifeBani"]
        if [len(row) for row in rows] != list(range(len(stations) - 1, 0, -1)):
            raise ValueError(f"Geometrie nevalidă pentru {route_key}, produs {key}")
        values = [value for row in rows for value in row]
        matrix_id = digest([station_id, values])
        previous_key = (*route_key, station_id, key)
        if matrix_id not in p_seen_matrices:
            base, old = p_previous.get(previous_key, (None, None))
            data = values if base is None else changes(old, values)
            insert(p_file, "NAVETA_MATRICE", ("ID", "ID_BAZA", "VALORI_JSON"), (matrix_id, base, compact(data)))
            p_seen_matrices.add(matrix_id)
        p_previous[previous_key] = (matrix_id, values)
        products[key] = {"matrice": matrix_id, "zile": product["zile"], "pdf": product["pdf"],
                         "paginaTraseu": product["paginaTraseu"], "paginiPdf": product["paginiPdf"]}
    insert(p_file, "NAVETA_TRASEE", ("JUDET", "LUNA", "REVIZIE", "GRUPA", "COD_TRASEU", "DENUMIRE", "ID_STATII", "PRODUSE_JSON"),
           (*p_publication, *route_key, p_route["denumireTraseu"], station_id, compact(products)))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("catalog", type=Path, help="directorul date-kbot cu index.json")
    parser.add_argument("iesire", type=Path, help="directorul pentru fișierele SQL")
    parser.add_argument("--revizie", action="append", default=[], metavar="AAAA-LL=N",
                        help="versiune pentru o publicare corectată, implicit 1")
    args = parser.parse_args()
    revisions = dict(item.split("=", 1) for item in args.revizie)
    args.iesire.mkdir(parents=True, exist_ok=True)
    seen_stations, seen_matrices, previous = set(), set(), {}
    months = read_json(args.catalog / "index.json")["luni"]
    for record in sorted(months, key=lambda p_record: p_record["luna"]):
        month = record["luna"]
        revision = int(revisions.get(month, 1))
        index_path = args.catalog / record["fisier"]
        entries = read_json(index_path)["trasee"]
        paths = [index_path.parent / entry["fisier"] for entry in entries]
        edition = digest([SOURCE, [digest(teacher_route(route)) for route in paths]])
        with (args.iesire / f"SC01_02_Prahova_{month}_r{revision}.sql").open("w", encoding="utf-8", newline="\n") as output:
            output.write("-- SLICE-SC01-02. Date publice CJ Prahova, transport cadre.\n"
                         "SET NAMES utf8mb4;\nSET @NAVETA_SQL_MODE = @@SESSION.SQL_MODE;\n"
                         "SET SESSION SQL_MODE = 'NO_BACKSLASH_ESCAPES';\nSTART TRANSACTION;\n")
            publication = (29, month + "-01", revision)
            insert(output, "NAVETA_PUBLICATII", ("JUDET", "LUNA", "REVIZIE", "SURSA", "CONTINUT_SHA256"), (*publication, SOURCE, edition), False)
            output.write("SET @NAVETA_CONTINUT_OK = (SELECT CONTINUT_SHA256 = " + literal(edition)
                         + f" FROM AVACONT_COMUN.NAVETA_PUBLICATII WHERE JUDET = 29 AND LUNA = '{month}-01' AND REVIZIE = {revision});\n")
            for route in paths:
                write_route(output, teacher_route(route), publication, seen_stations, seen_matrices, previous)
            output.write("COMMIT;\nSET SESSION SQL_MODE = @NAVETA_SQL_MODE;\n")


if __name__ == "__main__":
    main()
