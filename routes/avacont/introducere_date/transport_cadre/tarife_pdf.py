"""SLICE-SC01-09. Reads the tariff PDFs of CJ Prahova (one PDF per group and product) into route tables.

A route is a square matrix of stations (blank diagonal). The PDF cuts it into tiles of at most about 20 rows and 17
columns, printed in this order: top-left, top-right, then the next band of rows (left, right) and so on. Every tile is a
grid of filled rectangles (the cell backgrounds); the words of the page are put into those cells by position, so no cell
is guessed from the text flow.

    Tile kinds:  has row names (first column holds the station of the row)  /  has column names (first row holds stations)
    The first tile of a route has both and carries the title (code, name, month, days).

The result of ``read_pdf`` is a list of ``RouteTable`` in the order of the PDF. Nothing here touches the database.
"""

import re
from bisect import bisect_right
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

import pymupdf

# One cell rectangle is within this many points of another when both belong to the same row or column.
_EDGE_TOLERANCE = 1.0
_NUMBER = re.compile(r"^\d{1,3}(?:,\d{3})*(?:\.\d+)?$|^\d+(?:[.,]\d+)?$")
_MONTH = re.compile(r"Valabile in luna\s+([A-Za-z]+)\s+(\d{4})", re.IGNORECASE)
_DAYS = re.compile(r"Numar zile:\s*(\d+)", re.IGNORECASE)


class TariffPdfError(ValueError):
    """The PDF is not in the shape this reader knows; the text is for the operator."""


@dataclass
class RouteTable:
    code: str
    name: str
    month_name: str
    year: int
    days: int | None
    first_page: int
    stations: list = field(default_factory=list)
    # cells[row][col] = price in bani, or None when the cell is blank (the diagonal included)
    cells: list = field(default_factory=list)
    # Where each PDF page sits in the matrix: {"pagina", "plecare": [first, last], "sosire": [first, last]}, 1-based, inclusive
    tiles: list = field(default_factory=list)


def _clean(p_text):
    return " ".join(p_text.split())


def _cluster(p_values):
    """Sorted starts of the groups of values that lie within the tolerance of each other."""
    starts = []
    for value in sorted(p_values):
        if not starts or value - starts[-1][-1] > _EDGE_TOLERANCE:
            starts.append([value])
        else:
            starts[-1].append(value)
    return [group[0] for group in starts]


def _bani(p_text, p_where):
    # «1,016.0»: the comma separates thousands when a point follows; alone it is the decimal sign.
    plain = p_text.replace(",", "") if "." in p_text else p_text.replace(",", ".")
    try:
        value = Decimal(plain)
    except InvalidOperation as error:
        raise TariffPdfError(f"Valoarea «{p_text}» nu este un număr ({p_where}).") from error
    bani = value * 100
    if bani != bani.to_integral_value() or bani < 0:
        raise TariffPdfError(f"Valoarea «{p_text}» nu este o sumă în lei și bani ({p_where}).")
    return int(bani)


def _page_grid(p_page):
    """The text of every cell of the page: (rows, title_lines). ``rows`` is a list of lists of cleaned text."""
    rects = []
    for drawing in p_page.get_drawings():
        if drawing["type"] == "f" and len(drawing["items"]) == 1 and drawing["items"][0][0] == "re":
            rects.append(drawing["rect"])
    if not rects:
        raise TariffPdfError(f"Pagina {p_page.number + 1} nu conține un tabel de tarife.")
    col_starts = _cluster([rect.x0 for rect in rects])
    row_starts = _cluster([rect.y0 for rect in rects])
    left, top = col_starts[0], row_starts[0]
    right, bottom = max(rect.x1 for rect in rects), max(rect.y1 for rect in rects)
    if len(rects) != len(col_starts) * len(row_starts):
        raise TariffPdfError(f"Tabelul paginii {p_page.number + 1} nu este o grilă completă.")
    pieces = [[[] for _ in col_starts] for _ in row_starts]
    title = []
    # Lines, not words: a name that wraps at a space keeps that space at the end of its line, one that wraps inside a word
    # (or after a hyphen or bracket) does not, so joining the lines as they are gives the name as printed.
    for block in p_page.get_text("dict")["blocks"]:
        for line in block.get("lines", ()):
            x0, y0, x1, y1 = line["bbox"]
            text = "".join(span["text"] for span in line["spans"])
            center_x, center_y = (x0 + x1) / 2, (y0 + y1) / 2
            if center_y < top - _EDGE_TOLERANCE:
                title.append((round(y0), x0, text))
                continue
            if center_x < left or center_x > right or center_y > bottom:
                continue
            col = bisect_right(col_starts, center_x + _EDGE_TOLERANCE) - 1
            row = bisect_right(row_starts, center_y + _EDGE_TOLERANCE) - 1
            pieces[row][col].append((round(y0), x0, text))
    rows = [[_clean("".join(line[2] for line in sorted(cell))) for cell in row] for row in pieces]
    lines, last_y = [], None
    for y, x, text in sorted(title):
        if last_y is None or abs(y - last_y) > 2:
            lines.append([])
        lines[-1].append(text)
        last_y = y
    return rows, [_clean(" ".join(line)) for line in lines]


def _is_name(p_text):
    return p_text != "" and not _NUMBER.match(p_text)


def _read_title(p_lines, p_page):
    text = " ".join(p_lines)
    month = _MONTH.search(text)
    if month is None or len(p_lines) < 3:
        raise TariffPdfError(f"Pagina {p_page} nu are titlul de tarif așteptat (traseu, luna).")
    days = _DAYS.search(text)
    route = p_lines[-1].split(" ", 1)
    if len(route) != 2:
        raise TariffPdfError(f"Pagina {p_page}: traseul nu are cod și denumire.")
    return route[0], route[1], month.group(1), int(month.group(2)), int(days.group(1)) if days else None


def read_pdf(p_path):
    """Every route of the PDF, with stations and prices; checks the shape of every tile and of the whole matrix."""
    routes = []
    current = None
    block_row = block_rows = col_offset = tile_cols = 0
    names_down, names_across = [], []
    with pymupdf.open(p_path) as document:
        for page in document:
            number = page.number + 1
            rows, title = _page_grid(page)
            has_header = any(_is_name(cell) for cell in rows[0][1:]) if len(rows[0]) > 1 else _is_name(rows[0][0])
            has_labels = any(_is_name(row[0]) for row in rows[1:]) if has_header else _is_name(rows[0][0])
            if title:
                if current is not None:
                    _finish(current, names_down, names_across)
                code, name, month_name, year, days = _read_title(title, number)
                current = RouteTable(code, name, month_name, year, days, number)
                routes.append(current)
                names_down, names_across = [], []
                block_row = block_rows = col_offset = tile_cols = 0
                if not (has_header and has_labels):
                    raise TariffPdfError(f"Pagina {number}: primul tabel al traseului {code} nu are antetele.")
            elif current is None:
                raise TariffPdfError(f"Pagina {number} nu începe cu titlul unui traseu.")
            data = [row[1:] if has_labels else row for row in (rows[1:] if has_header else rows)]
            if not data or not data[0]:
                raise TariffPdfError(f"Pagina {number}: tabelul nu are valori.")
            if has_labels and not title:
                # A new band of rows starts at the left edge.
                block_row += block_rows
                col_offset = 0
            elif not has_labels:
                col_offset += tile_cols
            if has_labels:
                block_rows = len(data)
                names_down.extend(row[0] for row in (rows[1:] if has_header else rows))
            if has_header:
                names_across.extend(rows[0][1:] if has_labels else rows[0])
            tile_cols = len(data[0])
            _place(current, data, block_row, col_offset, number)
    if current is not None:
        _finish(current, names_down, names_across)
    return routes


def _place(p_route, p_data, p_row, p_col, p_page):
    need_rows = p_row + len(p_data)
    need_cols = p_col + len(p_data[0])
    while len(p_route.cells) < need_rows:
        p_route.cells.append([])
    for index, values in enumerate(p_data):
        target = p_route.cells[p_row + index]
        if len(values) != len(p_data[0]):
            raise TariffPdfError(f"Pagina {p_page}: rânduri de lungimi diferite.")
        while len(target) < need_cols:
            target.append(None)
        for offset, text in enumerate(values):
            where = f"traseul {p_route.code}, pagina {p_page}"
            target[p_col + offset] = _bani(text, where) if text != "" else None
    p_route.tiles.append({"pagina": p_page, "plecare": [p_row + 1, need_rows], "sosire": [p_col + 1, need_cols]})


def _finish(p_route, p_names_down, p_names_across):
    count = len(p_names_down)
    where = f"traseul {p_route.code}"
    if count < 2 or len(p_names_across) != count or len(p_route.cells) != count or any(len(row) != count for row in p_route.cells):
        raise TariffPdfError(f"Matricea {where} nu este pătrată ({count} stații pe rânduri, {len(p_names_across)} pe coloane).")
    for down, across in zip(p_names_down, p_names_across, strict=True):
        # The row names are the full names. The column header is cut or glued to its neighbour in the PDF (a long name wraps inside
        # a word and overflows the cell), so it is only a sanity check: the same first letters, spaces ignored. The matrix itself
        # is guarded by the squareness and the symmetry checks below.
        plain_down, plain_across = down.replace(" ", ""), across.replace(" ", "")
        if plain_across == "" or (plain_down[:4] not in plain_across and plain_across[:4] not in plain_down):
            raise TariffPdfError(f"{where}: stația «{down}» nu coincide cu antetul coloanei «{across}».")
    for low in range(count):
        if p_route.cells[low][low] is not None:
            raise TariffPdfError(f"{where}: diagonala conține o valoare la stația «{p_names_down[low]}».")
        for high in range(low + 1, count):
            if p_route.cells[low][high] != p_route.cells[high][low]:
                raise TariffPdfError(f"{where}: tariful «{p_names_down[low]}» – «{p_names_down[high]}» diferă după sens.")
    p_route.stations = list(p_names_down)
    # Like the catalog already published: the range of a tile covers the cells off the diagonal only (a tile that holds just the
    # last station ends one before it), which is all a lookup of a pair of different stations needs.
    for tile in p_route.tiles:
        rows = [row for row in range(tile["plecare"][0], tile["plecare"][1] + 1)
                if any(row != col for col in range(tile["sosire"][0], tile["sosire"][1] + 1))]
        cols = [col for col in range(tile["sosire"][0], tile["sosire"][1] + 1)
                if any(row != col for row in range(tile["plecare"][0], tile["plecare"][1] + 1))]
        tile["plecare"], tile["sosire"] = [rows[0], rows[-1]], [cols[0], cols[-1]]


def upper_triangle(p_route):
    """The prices above the diagonal, row by row: row i holds the pairs (i, i+1) .. (i, last)."""
    count = len(p_route.stations)
    return [[p_route.cells[low][high] for high in range(low + 1, count)] for low in range(count - 1)]
