"""SLICE-SC01-09. The download of the tariffs of one month, run on a background thread, one at a time.

Downloading and reading about eighty PDFs takes about a minute, far past what a request should hold open, so the route
starts a job and the window asks for its progress. The deployment is locked to one gunicorn worker (gunicorn.conf.py), so
the state lives in memory; the MariaDB lock ``kbot_naveta_catalog`` keeps a second process out all the same.

The lock covers the download, the reading and the saving. The month is published only after every route is in, in one
transaction; on any error nothing is published, the lock is released and the files of the month are removed, so a retry
starts clean.

When the catalog is EMPTY (nothing published at all), the job first brings every month of the year that the site lists,
oldest first, all in ONE transaction (all of them or none, so a retry starts from the same empty catalog), and only then
checks the month that was asked for: a month the site does not have yet is told as a warning, the other months stay.
"""

import logging
import threading
import time
from datetime import date

from utils.database import get_kbot_connection

from . import tarife_import, tarife_pdf, tarife_site

logger = logging.getLogger(__name__)

BUSY_TEXT = "Descărcarea nomenclatoarelor este în curs. Așteptați finalizarea."
_MAX_LINES = 500
_state_lock = threading.Lock()
_state = {"stare": "liber", "luna": "", "linii": [], "eroare": None, "procent": 0, "avertisment": ""}


def _say(p_text):
    with _state_lock:
        _state["linii"].append(p_text)
        del _state["linii"][:-_MAX_LINES]


def _percent(p_from, p_to):
    """A callback that moves the bar from p_from to p_to as a fraction (0..1) of one step is reported."""
    def report(p_fraction):
        with _state_lock:
            _state["procent"] = round(p_from + (p_to - p_from) * min(1.0, max(0.0, p_fraction)))
    return report


def snapshot(p_since):
    with _state_lock:
        return {"stare": _state["stare"], "luna": _state["luna"], "eroare": _state["eroare"], "procent": _state["procent"],
                "avertisment": _state["avertisment"], "jurnal": _state["linii"][p_since:], "jurnalTotal": len(_state["linii"])}


def _try_lock(p_conn):
    cursor = p_conn.cursor()
    cursor.execute("SELECT GET_LOCK(%s, 0)", (tarife_import.LOCK_NAME,))
    return cursor.fetchone()[0] == 1


def start(p_db_name, p_year, p_month):
    """Starts the download of a month (of the whole year first, when the catalog is empty). Returns "existenta" when the month is already published, "pornita" when the job runs,
    "ocupat" when another download holds the lock."""
    conn = get_kbot_connection(p_db_name)
    try:
        with _state_lock:
            if _state["stare"] == "in lucru":
                conn.close()
                return "ocupat"
        if not _try_lock(conn):
            conn.close()
            return "ocupat"
        # Checked again under the lock: another user may have just finished the same month.
        cursor = conn.cursor(dictionary=True)
        if tarife_import.month_exists(cursor, date(p_year, p_month, 1)):
            _release(conn)
            return "existenta"
        whole_year = not tarife_import.has_publications(cursor)
        with _state_lock:
            _state.update(stare="in lucru", luna=tarife_site.month_label(p_year, p_month), linii=[], eroare=None, procent=2,
                          avertisment="")
        threading.Thread(target=_run, args=(conn, p_year, p_month, whole_year), name="naveta-descarcare", daemon=True).start()
        return "pornita"
    except Exception:
        _release(conn)
        raise


def _release(p_conn):
    try:
        cursor = p_conn.cursor()
        cursor.execute("SELECT RELEASE_LOCK(%s)", (tarife_import.LOCK_NAME,))
        cursor.fetchone()
    except Exception:
        logger.exception("Transport cadre: the catalog lock could not be released")
    finally:
        p_conn.close()


def _phases(p_from, p_to):
    """The three callbacks of one month (download, reading, saving) inside the part p_from..p_to of the bar."""
    span = p_to - p_from
    return (_percent(p_from, p_from + span * 0.45), _percent(p_from + span * 0.45, p_from + span * 0.75),
            _percent(p_from + span * 0.75, p_to))


def _bring_month(p_cursor, p_year, p_month, p_page_url, p_from, p_to):
    """Downloads, reads and writes one month (no commit); returns the number of routes."""
    label = tarife_site.month_label(p_year, p_month)

    def say(p_text):
        _say(f"{label}: {p_text}")

    download, reading, saving = _phases(p_from, p_to)
    files = tarife_site.month_files(p_page_url)
    say(f"găsite {len(files)} grupe, câte 7 fișiere.")
    folder = tarife_site.download_month(p_year, p_month, files, say, download)
    routes = tarife_import.read_month(folder, p_year, p_month, say, reading)
    say(f"citite {len(routes)} trasee. Salvez luna.")
    tarife_import.publish(p_cursor, routes, p_year, p_month, say, saving)
    return len(routes)


_PLAIN_ERRORS = (tarife_site.SiteError, tarife_import.MonthImportError, tarife_pdf.TariffPdfError)


def _run(p_conn, p_year, p_month, p_whole_year):
    started = time.time()
    touched = []
    try:
        cursor = p_conn.cursor(dictionary=True)
        links = tarife_site.month_links()
        if p_whole_year:
            months = sorted(month for year, month in links if year == p_year)
            if not months:
                raise tarife_site.SiteError(f"Site-ul CJ Prahova nu are încă tarife pentru anul {p_year}.")
            _say(f"Pe server nu există încă niciun tarif: aduc toate lunile anului {p_year} de pe site, de la prima la ultima.")
        else:
            if (p_year, p_month) not in links:
                raise tarife_site.SiteError(f"Site-ul CJ Prahova nu are încă tarifele pentru {tarife_site.month_label(p_year, p_month)}.")
            months = [p_month]
        done, skipped, total_routes = [], [], 0
        try:
            for index, month in enumerate(months):
                label = tarife_site.month_label(p_year, month)
                folder = tarife_site.STORAGE / label
                touched.append(folder)
                part = 96.0 / len(months)
                # A month is written whole or not at all: in the year run a month that cannot be read is undone up to its own
                # savepoint and the run goes on with the next one (the other months stay), the reason is told at the end.
                if p_whole_year:
                    cursor.execute("SAVEPOINT naveta_luna")
                try:
                    total_routes += _bring_month(cursor, p_year, month, links[(p_year, month)], 3 + part * index, 3 + part * (index + 1))
                except _PLAIN_ERRORS as error:
                    if not p_whole_year:
                        raise
                    cursor.execute("ROLLBACK TO SAVEPOINT naveta_luna")
                    logger.error("Transport cadre: month %s skipped: %s", label, error, exc_info=error)
                    tarife_site.forget_month(folder)
                    skipped.append((label, str(error)))
                    _say(f"{label}: nu a putut fi adusă. {error}")
                    continue
                if p_whole_year:
                    cursor.execute("RELEASE SAVEPOINT naveta_luna")
                done.append(month)
            if not done:
                raise tarife_site.SiteError("Nu a putut fi adusă nicio lună de tarife." + _skipped_text(skipped))
            p_conn.commit()
        except Exception:
            p_conn.rollback()
            raise
        names = ", ".join(tarife_site.month_label(p_year, month) for month in done)
        _say(f"Publicat: {names} ({total_routes} trasee, {round(time.time() - started)} secunde).")
        warning = _final_warning(p_year, p_month, done, skipped, names)
        if warning:
            _say(warning)
        with _state_lock:
            _state.update(stare="gata", procent=100, avertisment=warning)
    except _PLAIN_ERRORS as error:
        _fail(touched, str(error), error)
    except Exception as error:
        _fail(touched, "Descărcarea nomenclatoarelor a eșuat. Verificați jurnalul serverului.", error)
    finally:
        _release(p_conn)


def _skipped_text(p_skipped):
    """The months that could not be read, in plain words first and the technical reasons under them."""
    if not p_skipped:
        return ""
    return ("\n\nDetalii tehnice:\n" + "\n".join(f"{label}: {reason}" for label, reason in p_skipped))


def _final_warning(p_year, p_month, p_done, p_skipped, p_names):
    """What the operator must still be told after a run that went through: the asked month is not there, or months were left out."""
    lines = []
    asked = tarife_site.month_label(p_year, p_month)
    if p_month not in p_done:
        asked_skipped = any(label == asked for label, _ in p_skipped)
        lines.append(f"Tarifele pentru {asked} nu au putut fi citite din fișierele de pe site." if asked_skipped
                     else f"Site-ul CJ Prahova nu are încă tarifele pentru {asked}.")
        lines.append(f"Au fost aduse tarifele pentru: {p_names}.")
    others = [label for label, _ in p_skipped if label != asked]
    if others:
        lines.append("Nu au putut fi aduse tarifele pentru: " + ", ".join(others) + ".")
    if not lines:
        return ""
    return " ".join(lines) + _skipped_text(p_skipped)


def _fail(p_folders, p_text, p_error):
    logger.error("Transport cadre: the tariff download failed: %s", p_error, exc_info=p_error)
    for folder in p_folders:
        tarife_site.forget_month(folder)
    _say("EROARE: " + p_text)
    with _state_lock:
        _state.update(stare="eroare", eroare=p_text)
