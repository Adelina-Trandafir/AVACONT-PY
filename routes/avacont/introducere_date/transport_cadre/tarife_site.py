"""SLICE-SC01-09. Finds the tariff PDFs of a month on the CJ Prahova site and downloads them.

The main page lists a link per month (the text is «Noiembrie 2026»). The page of a month has one panel per group (title
«Grupa 1» ...) and the PDF links of that group in the panel. Nothing here assumes a fixed address or a fixed position:
the month is found by the text of its link, the group by the title of its panel, the product by the name of the file.
"""

import re
import shutil
import ssl
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from pathlib import Path

MAIN_PAGE = "https://cjph.ro/tarife-bilete-abonamente-lunare-si-abonamente-elevi/"
ALLOWED_HOST = "cjph.ro"
MONTH_NAMES = ["Ianuarie", "Februarie", "Martie", "Aprilie", "Mai", "Iunie", "Iulie", "August", "Septembrie", "Octombrie",
               "Noiembrie", "Decembrie"]
# Where the PDFs are kept, as «<Luna AAAA>/Grupa N/<name>.pdf» (the model of Surse/TRANSPORT).
STORAGE = Path("cache") / "transport_cadre"
# cjph.ro sends only its own certificate: the intermediate one and its root are kept here (verification stays on).
CHAIN_FILE = Path(__file__).with_name("cjph_chain.txt")

_TIMEOUT = 60
_MAX_PAGE = 5 * 1024 * 1024
_MAX_PDF = 40 * 1024 * 1024
# The site has typos in some names (G5_Abonament_Lunar_L_D.pdf, with an underscore), so L-D and L_D are the same.
_FILE = re.compile(r"^G(\d+)_(Bilete|Abonament_(Lunar|Saptamanal)_(L[-_][VSD])|Abonament_Elev_\d+_zile)\.pdf$")
_MONTH_LINK = re.compile(r"^(\w+) (\d{4})$")
_PANEL_TITLE = re.compile(r'vc_tta-title-text">\s*Grupa\s+(\d+)\s*<', re.IGNORECASE)
_PDF_LINK = re.compile(r'href="([^"]+\.pdf)"', re.IGNORECASE)


class SiteError(RuntimeError):
    """The site did not answer as expected; the text is for the operator."""


class _Anchors(HTMLParser):
    def __init__(self):
        super().__init__()
        self.found = []
        self._href = None
        self._text = []

    def handle_starttag(self, p_tag, p_attrs):
        if p_tag == "a":
            self._href = dict(p_attrs).get("href")
            self._text = []

    def handle_data(self, p_data):
        if self._href is not None:
            self._text.append(p_data)

    def handle_endtag(self, p_tag):
        if p_tag == "a" and self._href is not None:
            self.found.append((self._href, " ".join("".join(self._text).split())))
            self._href = None


def month_label(p_year, p_month):
    return f"{MONTH_NAMES[p_month - 1]} {p_year}"


def _checked_url(p_url, p_base=MAIN_PAGE):
    url = urllib.parse.urljoin(p_base, p_url)
    parts = urllib.parse.urlsplit(url)
    host = parts.hostname or ""
    if parts.scheme != "https" or not (host == ALLOWED_HOST or host.endswith("." + ALLOWED_HOST)):
        raise SiteError("Adresa găsită pe site nu aparține site-ului CJ Prahova și a fost ignorată.")
    return url


def _context():
    """The system certificates plus the chain cjph.ro leaves out (see cjph_chain.txt); the verification stays on."""
    context = ssl.create_default_context()
    context.load_verify_locations(cafile=str(CHAIN_FILE))
    return context


def _detail(p_text):
    return "\n\nDetalii tehnice: " + p_text


def _fetch(p_url, p_limit):
    request = urllib.request.Request(p_url, headers={"User-Agent": "Mozilla/5.0 (compatible; KBOT)"})
    try:
        with urllib.request.urlopen(request, timeout=_TIMEOUT, context=_context()) as answer:  # noqa: S310 - https and host checked by _checked_url
            body = answer.read(p_limit + 1)
    except urllib.error.HTTPError as error:
        # The site answered but refused: a server address blocked by the site shows up here (403, 429, 503).
        raise SiteError("Site-ul CJ Prahova nu a permis descărcarea tarifelor acum. Încercați mai târziu; dacă se repetă, "
                        "anunțați administratorul K-BOT." + _detail(f"răspuns HTTP {error.code} la {p_url}.")) from error
    except OSError as error:
        # Plain words first; the technical reason underneath is for the administrator (it is also in the chain and the server log).
        reason = getattr(error, "reason", error)
        if isinstance(reason, ssl.SSLError):
            raise SiteError("K-BOT nu poate verifica certificatul de securitate al site-ului CJ Prahova, așa că nu descarcă "
                            "tarifele. Anunțați administratorul K-BOT: trebuie actualizat certificatul păstrat de K-BOT "
                            "pentru acest site." + _detail(f"verificarea certificatului a eșuat pentru {p_url} ({reason}). "
                                                           f"Certificatele păstrate sunt în {CHAIN_FILE.name}.")) from error
        raise SiteError("Serverul K-BOT nu poate ajunge la site-ul CJ Prahova. Încercați din nou mai târziu; dacă se repetă, "
                        "anunțați administratorul K-BOT." + _detail(f"{type(reason).__name__}: {reason} ({p_url}).")) from error
    if len(body) > p_limit:
        raise SiteError("Un fișier de pe site-ul CJ Prahova este mai mare decât se așteaptă.")
    return body


def month_links():
    """{(year, month): address of the page} for every month the main page lists (the link text is «Noiembrie 2026»)."""
    html = _fetch(_checked_url(MAIN_PAGE), _MAX_PAGE).decode("utf-8", errors="replace")
    parser = _Anchors()
    parser.feed(html)
    names = {name.casefold(): number for number, name in enumerate(MONTH_NAMES, 1)}
    links = {}
    for href, text in parser.found:
        found = _MONTH_LINK.match(text)
        if found is not None and found.group(1).casefold() in names:
            links.setdefault((int(found.group(2)), names[found.group(1).casefold()]), _checked_url(href))
    return links


def month_page_url(p_year, p_month):
    """The address of the page of a month, from the main page; SiteError when the site does not list the month."""
    url = month_links().get((p_year, p_month))
    if url is None:
        raise SiteError(f"Site-ul CJ Prahova nu are încă tarifele pentru {month_label(p_year, p_month)}.")
    return url


def month_files(p_page_url):
    """{group: {file name: url}} for the PDFs of the month page, the student pass left out; every group must be complete."""
    html = _fetch(p_page_url, _MAX_PAGE).decode("utf-8", errors="replace")
    groups, current = {}, None
    for match in re.finditer(_PANEL_TITLE.pattern + "|" + _PDF_LINK.pattern, html, re.IGNORECASE):
        if match.group(1) is not None:
            current = int(match.group(1))
            groups.setdefault(current, {})
            continue
        url = _checked_url(match.group(2), p_page_url)
        name = Path(urllib.parse.urlsplit(url).path).name
        found = _FILE.match(name)
        if current is None or found is None or "Elev" in name:
            continue
        if int(found.group(1)) != current:
            raise SiteError(f"Fișierul {name} apare sub «Grupa {current}», nu sub grupa lui.")
        groups[current][name] = url
    if not groups:
        raise SiteError("Pagina lunii nu conține grupe de tarife.")
    for group, files in groups.items():
        if len(files) != 7:
            raise SiteError(f"Grupa {group} are {len(files)} fișiere de tarife în loc de 7. Descărcarea s-a oprit.")
    return groups


def download_month(p_year, p_month, p_files, p_say, p_progress=None):
    """Saves every PDF under STORAGE/<Luna AAAA>/Grupa N/ with its own name; returns the folder."""
    folder = STORAGE / month_label(p_year, p_month)
    total = sum(len(files) for files in p_files.values())
    done = 0
    for group in sorted(p_files):
        target = folder / f"Grupa {group}"
        target.mkdir(parents=True, exist_ok=True)
        for name, url in sorted(p_files[group].items()):
            body = _fetch(url, _MAX_PDF)
            if not body.startswith(b"%PDF"):
                raise SiteError(f"Fișierul {name} descărcat de pe site nu este un PDF.")
            (target / name).write_bytes(body)
            done += 1
            if p_progress is not None:
                p_progress(done / total)
        p_say(f"Descărcat grupa {group}: {done} din {total} fișiere.")
    return folder


def forget_month(p_folder):
    """Removes the downloaded files of a month that was not published (so a retry starts clean)."""
    shutil.rmtree(p_folder, ignore_errors=True)
