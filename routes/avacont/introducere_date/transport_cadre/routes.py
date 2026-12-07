"""API autentificat pentru catalog, pontaj și deconturi, SLICE-SC01-02."""

import json
import logging
from datetime import date
from functools import wraps

from flask import g, request

from routes.auth.guard import require_session
from utils.database import get_kbot_connection

from ... import avacont_bp
from ...common import json_utf8
from ..operatii import NoteC
from . import catalog, decont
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


@avacont_bp.get(ROOT + "/luni")
@require_session
@endpoint
def months(p_conn, p_cursor, p_sid):
    year = integer_arg("an", 2000, 9998)
    p_cursor.execute("SELECT MONTH(Luna) AS luna, Inchisa AS inchisa FROM NavetaCadre_Luni "
                     "WHERE IdSubunitate = %s AND Luna >= %s AND Luna < %s ORDER BY Luna DESC",
                     (p_sid, date(year, 1, 1), date(year + 1, 1, 1)))
    return [{"luna": row["luna"], "inchisa": bool(row["inchisa"])} for row in p_cursor.fetchall()]


@avacont_bp.get(ROOT + "/persoane")
@require_session
@endpoint
def people(p_conn, p_cursor, p_sid):
    name = decont.required_text(request.args, "nume", 120)
    escaped = name.replace("!", "!!").replace("%", "!%").replace("_", "!_")
    p_cursor.execute("SELECT IdOm AS idOm, Nume AS nume FROM Persoane WHERE Nume LIKE %s ESCAPE '!' ORDER BY Nume LIMIT 100",
                     (f"%{escaped}%",))
    return p_cursor.fetchall()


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


@avacont_bp.get(ROOT + "/tarif")
@require_session
@endpoint
def quote(p_conn, p_cursor, p_sid):
    edition, group, code = selected_route()
    selection = {"revizie": edition, "grupa": group, "cod": code,
                 "produs": decont.required_text(request.args, "produs", 35),
                 "plecare": integer_arg("plecare", 1, 65535), "sosire": integer_arg("sosire", 1, 65535)}
    return catalog.quote(p_cursor, selected_month(), selection)


def month_data(p_cursor, p_sid, p_month, p_lock=False):
    sql = "SELECT Versiune, Inchisa, HotarareCA, DateJson FROM NavetaCadre_Luni WHERE IdSubunitate = %s AND Luna = %s"
    p_cursor.execute(sql + (" FOR UPDATE" if p_lock else ""), (p_sid, p_month))
    row = p_cursor.fetchone()
    if row is None:
        return {"versiune": 0, "inchisa": False, "hotarareCA": "", "prezenta": [], "deconturi": []}
    return {**json.loads(row["DateJson"]), "versiune": row["Versiune"], "inchisa": bool(row["Inchisa"]),
            "hotarareCA": row["HotarareCA"]}


@avacont_bp.get(ROOT + "/luna")
@require_session
@endpoint
def get_month(p_conn, p_cursor, p_sid):
    return month_data(p_cursor, p_sid, selected_month())


@avacont_bp.get(ROOT + "/stare")
@require_session
@endpoint
def state(p_conn, p_cursor, p_sid):
    p_cursor.execute("SELECT Versiune AS versiune, Inchisa AS inchisa FROM NavetaCadre_Luni WHERE IdSubunitate = %s AND Luna = %s",
                     (p_sid, selected_month()))
    row = p_cursor.fetchone()
    return {"versiune": row["versiune"], "inchisa": bool(row["inchisa"])} if row else {"versiune": 0, "inchisa": False}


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
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        raise NavetaError("Datele lunii lipsesc.")
    version = decont.integer(body, "versiune", 0, 2147483647)
    close = body.get("inchisa") is True
    approval = decont.required_text(body, "hotarareCA", 200) if close else ""
    try:
        p_cursor.execute("INSERT INTO NavetaCadre_Luni (IdSubunitate, Luna, DateJson) VALUES (%s, %s, %s) "
                         "ON DUPLICATE KEY UPDATE Luna = Luna", (p_sid, month, '{"prezenta":[],"deconturi":[]}'))
        current = month_data(p_cursor, p_sid, month, p_lock=True)
        if current["inchisa"] or current["versiune"] != version:
            raise NavetaError("Luna a fost modificată sau închisă între timp. Reîncărcați datele.", 409)
        presence = decont.presence(p_cursor, month, row_list(body, "prezenta"))
        expenses = decont.expenses(p_cursor, month, presence, row_list(body, "deconturi"))
        if close and not expenses:
            raise NavetaError("Introduceți cel puțin un decont înainte de închiderea lunii.")
        data = {"prezenta": list(presence.values()), "deconturi": expenses}
        p_cursor.execute("UPDATE NavetaCadre_Luni SET Versiune = Versiune + 1, Inchisa = %s, HotarareCA = %s, DateJson = %s "
                         "WHERE IdSubunitate = %s AND Luna = %s",
                         (close, approval, json.dumps(data, ensure_ascii=False, separators=(",", ":")), p_sid, month))
        p_conn.commit()
        return {**data, "versiune": version + 1, "inchisa": close, "hotarareCA": approval}
    except Exception:
        p_conn.rollback()
        raise
