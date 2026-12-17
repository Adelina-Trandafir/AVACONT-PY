"""API autentificat pentru catalog, pontaj și deconturi, SLICE-SC01-02 / SC01-05."""

import logging
from datetime import date
from functools import wraps

from flask import g, request

from routes.auth.guard import require_session
from utils import persoane
from utils.database import get_kbot_connection

from ... import avacont_bp
from ...common import json_utf8
from ..operatii import NoteC
from . import calendar_work, catalog, decont, storage, tarife_job
from .catalog import NavetaError


logger = logging.getLogger(__name__)
ROOT = "/api/avacont/transport-cadre"


def endpoint(p_action):
    @wraps(p_action)
    def run():
        conn = None
        try:
            conn = get_kbot_connection(g.session.db_name)
            cursor = conn.cursor(dictionary=True)
            sid = integer_arg("idsubunitate", 1, 2147483647)
            NoteC.subunitate_pentru(cursor, None, sid)
            return json_utf8(p_action(conn, cursor, sid), 200)
        except (NavetaError, NoteC.NoteCEroare) as error:
            return json_utf8({"error": str(error)}, error.status)
        except Exception:
            logger.exception("Eroare în modulul Transport cadre (%s)", p_action.__name__)
            return json_utf8({"error": "Transport cadre nu este disponibil. Verificați instalarea și jurnalul KBOT."}, 500)
        finally:
            if conn is not None:
                conn.close()
    return run


def integer_arg(p_key, p_low, p_high):
    try:
        value = int(request.args.get(p_key, ""))
    except ValueError:
        value = 0
    return decont.integer({p_key: value}, p_key, p_low, p_high)


def selected_month():
    return date(integer_arg("an", 2000, 9998), integer_arg("luna", 1, 12), 1)


def selected_route():
    return (integer_arg("revizie", 1, 2147483647), integer_arg("grupa", 1, 65535),
            decont.required_text(request.args, "cod", 32))


def json_body():
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        raise NavetaError("Datele trimise lipsesc.")
    return body


@avacont_bp.get(ROOT + "/luni")
@require_session
@endpoint
def months(p_conn, p_cursor, p_sid):
    year = integer_arg("an", 2000, 9998)
    p_cursor.execute("SELECT MONTH(Luna) AS luna, Inchisa AS inchisa, HotarareCA AS hotarare FROM NavetaCadre_Luni "
                     "WHERE IdSubunitate = %s AND Luna >= %s AND Luna < %s ORDER BY Luna DESC",
                     (p_sid, date(year, 1, 1), date(year + 1, 1, 1)))
    return [{"luna": row["luna"], "inchisa": bool(row["inchisa"]), "hotarareCA": row["hotarare"] or ""}
            for row in p_cursor.fetchall()]


@avacont_bp.get(ROOT + "/persoane")
@require_session
@endpoint
def people(p_conn, p_cursor, p_sid):
    name = decont.required_text(request.args, "nume", 120)
    escaped = name.replace("!", "!!").replace("%", "!%").replace("_", "!_")
    p_cursor.execute("SELECT IdOm AS idOm, Nume AS nume, CNP AS cnp, IFNULL(Oras, '') AS oras FROM Persoane "
                     "WHERE Nume LIKE %s ESCAPE '!' ORDER BY Nume, CNP LIMIT 100", (f"%{escaped}%",))
    return p_cursor.fetchall()


@avacont_bp.post(ROOT + "/persoane")
@require_session
@endpoint
def teacher_add(p_conn, p_cursor, p_sid):
    body = json_body()
    code = decont.required_text(body, "cnp", 13)
    if persoane.cnp_of(code) != code:
        raise NavetaError("CNP-ul nu este valid. Scrieți cele 13 cifre, fără spații.")
    name = decont.required_text(body, "nume", 255)
    address = str(body.get("adresa") or "").strip()
    if len(address) > 255:
        raise NavetaError("Adresa poate avea cel mult 255 de caractere.")
    city = str(body.get("oras") or "").strip()
    if len(city) > 100:
        raise NavetaError("Orașul poate avea cel mult 100 de caractere.")
    p_cursor.execute("SELECT Nume FROM Persoane WHERE CNP = %s", (code,))
    existing = p_cursor.fetchone()
    if existing is not None:
        raise NavetaError(f"CNP-ul există deja în nomenclator: {existing['Nume']}.", 409)
    p_cursor.execute("INSERT INTO Persoane (CNP, Nume, Adresa, Oras) VALUES (%s, %s, %s, %s)",
                     (code, name, address or None, city or None))
    person_id = p_cursor.lastrowid
    p_conn.commit()
    return {"idOm": person_id, "nume": name, "cnp": code, "oras": city}


@avacont_bp.get(ROOT + "/nomenclator-persoane")
@require_session
@endpoint
def people_catalog(p_conn, p_cursor, p_sid):
    p_cursor.execute("SELECT IdOm AS idOm, Nume AS nume, CNP AS cnp, IFNULL(Adresa, '') AS adresa, IFNULL(Oras, '') AS oras "
                     "FROM Persoane ORDER BY Nume, CNP")
    return p_cursor.fetchall()


@avacont_bp.get(ROOT + "/publicatii")
@require_session
@endpoint
def publication_list(p_conn, p_cursor, p_sid):
    return catalog.publications(p_cursor)


@avacont_bp.get(ROOT + "/tarife-traseu")
@require_session
@endpoint
def route_tariffs(p_conn, p_cursor, p_sid):
    return catalog.route_tariffs(p_cursor, selected_month(), *selected_route())


@avacont_bp.get(ROOT + "/catalog")
@require_session
@endpoint
def route_list(p_conn, p_cursor, p_sid):
    return catalog.routes(p_cursor, selected_month())


@avacont_bp.get(ROOT + "/traseu")
@require_session
@endpoint
def route(p_conn, p_cursor, p_sid):
    stations, products, _ = catalog.route(p_cursor, selected_month(), *selected_route())
    return {"statii": stations, "produse": [{"cod": key, "denumire": catalog.PRODUCTS[key], "zile": product["zile"]}
                                           for key, product in products.items() if key in catalog.PRODUCTS]}


@avacont_bp.get(ROOT + "/statii")
@require_session
@endpoint
def station_list(p_conn, p_cursor, p_sid):
    """SLICE-SC01-13: every station name of the month's publication, once (the localities of the own-car choice)."""
    return catalog.station_names(p_cursor, selected_month())


@avacont_bp.get(ROOT + "/drum-scurt")
@require_session
@endpoint
def shortest_route(p_conn, p_cursor, p_sid):
    """SLICE-SC01-13: the cheapest route of the catalog between two stations (the price stands for the distance)."""
    return catalog.shortest(p_cursor, selected_month(), decont.required_text(request.args, "plecare", 255),
                            decont.required_text(request.args, "sosire", 255), decont.required_text(request.args, "produs", 35))


@avacont_bp.get(ROOT + "/tarif")
@require_session
@endpoint
def quote(p_conn, p_cursor, p_sid):
    edition, group, code = selected_route()
    selection = {"revizie": edition, "grupa": group, "cod": code,
                 "produs": decont.required_text(request.args, "produs", 35),
                 "plecare": integer_arg("plecare", 1, 32767), "sosire": integer_arg("sosire", 1, 32767)}
    return catalog.quote(p_cursor, selected_month(), selection)


@avacont_bp.get(ROOT + "/luna")
@require_session
@endpoint
def get_month(p_conn, p_cursor, p_sid):
    return storage.read(p_cursor, p_sid, selected_month())


@avacont_bp.get(ROOT + "/calendar")
@require_session
@endpoint
def month_days(p_conn, p_cursor, p_sid):
    """SLICE-SC01-12: the working days of a month, read again after the holidays were downloaded."""
    return calendar_work.month_calendar(p_cursor, selected_month())


@avacont_bp.get(ROOT + "/zile-libere")
@require_session
@endpoint
def year_days(p_conn, p_cursor, p_sid):
    """SLICE-SC01-12: the working days and the holidays of every month of a year."""
    return calendar_work.year_calendar(p_cursor, integer_arg("an", 2000, 9998))


@avacont_bp.post(ROOT + "/zile-libere/descarca")
@require_session
@endpoint
def download_holidays(p_conn, p_cursor, p_sid):
    """SLICE-SC01-12: brings the legal holidays of a year into AVACONT_COMUN."""
    year = decont.integer(json_body(), "an", 2000, 9998)
    try:
        count = calendar_work.download(p_cursor, year)
        p_conn.commit()
    except Exception:
        p_conn.rollback()
        raise
    return {"an": year, "numar": count}


@avacont_bp.get(ROOT + "/stare")
@require_session
@endpoint
def state(p_conn, p_cursor, p_sid):
    head = storage.header(p_cursor, p_sid, selected_month())
    return {"versiune": head["Versiune"], "inchisa": bool(head["Inchisa"])} if head else {"versiune": 0, "inchisa": False}


def row_list(p_body, p_key):
    rows = p_body.get(p_key)
    if not isinstance(rows, list) or len(rows) > 2000 or any(not isinstance(row, dict) for row in rows):
        raise NavetaError(f"Lista {p_key} este nevalidă.")
    return rows


@avacont_bp.post(ROOT + "/luna")
@require_session
@endpoint
def save_month(p_conn, p_cursor, p_sid):
    month = selected_month()
    body = json_body()
    version = decont.integer(body, "versiune", 0, 2147483647)
    approval = decont.required_text(body, "hotarareCA", 200) if body.get("inchisa") is True else None
    try:
        storage.save(p_cursor, p_sid, month, version, approval, row_list(body, "prezenta"), row_list(body, "deconturi"))
        p_conn.commit()
    except Exception:
        p_conn.rollback()
        raise
    return storage.read(p_cursor, p_sid, month)


@avacont_bp.post(ROOT + "/nomenclatoare/descarca")
@require_session
@endpoint
def download_catalog(p_conn, p_cursor, p_sid):
    """SLICE-SC01-09: downloads the tariffs of a month from the CJ Prahova site, unless the month is already published."""
    body = json_body()
    year = decont.integer(body, "an", 2000, 9998)
    month = decont.integer(body, "luna", 1, 12)
    outcome = tarife_job.start(g.session.db_name, year, month)
    if outcome == "ocupat":
        raise NavetaError(tarife_job.BUSY_TEXT, 409)
    return {"stare": outcome, "an": year, "luna": month}


@avacont_bp.get(ROOT + "/nomenclatoare/descarcare")
@require_session
@endpoint
def download_progress(p_conn, p_cursor, p_sid):
    """SLICE-SC01-09: where the download stands: state, error, and the log lines from ``de`` on."""
    try:
        since = max(0, int(request.args.get("de", "0")))
    except ValueError:
        since = 0
    return tarife_job.snapshot(since)
