"""
The API of the monthly scholarship statement (slices BRS0-02 BRS0-02). Secretary and accountant both work with it; only the
takeover into the accounting is refused to a Secretar / Administrator.

    GET  /api/avacont/stat-burse/subunitati
    GET  /api/avacont/stat-burse/context?idsubunitate=&an=<school year>        months, classes, banks, vacations
    GET  /api/avacont/stat-burse/elevi?idsubunitate=&an=
    GET  /api/avacont/stat-burse/valori?idsubunitate=&an=&luna=                the editions of the values and the one of a month
    POST /api/avacont/stat-burse/elev?idsubunitate=&an=                        add / change one pupil with class and rights
    POST /api/avacont/stat-burse/conditii?idsubunitate=&an=
    GET  /api/avacont/stat-burse/absente?idsubunitate=&an=&luna=               (calendar year of the month)
    POST /api/avacont/stat-burse/absente?idsubunitate=&an=&luna=
    POST /api/avacont/stat-burse/clasa?idsubunitate=&an=
    POST /api/avacont/stat-burse/vacante?idsubunitate=&an=
    POST /api/avacont/stat-burse/zile-libere?idsubunitate=                     {an}: downloads the legal holidays
    POST /api/avacont/stat-burse/luna?idsubunitate=&an=                        {an, luna}
    GET  /api/avacont/stat-burse/stat?idsubunitate=&idstat=
    POST /api/avacont/stat-burse/calculeaza | valideaza | revizie?idsubunitate=    {idStat, motiv}
    GET  /api/avacont/stat-burse/lista/din-burse?idsubunitate=&an=
    POST /api/avacont/stat-burse/lista/analizeaza | importa?idsubunitate=&an=
    POST /api/avacont/stat-burse/preluare/previzualizare | confirma?idsubunitate=   {idStat: [], an, luna, total}
"""
import logging
from functools import wraps

from flask import g, request

from routes.auth.guard import require_session
from utils import partner_accounts
from utils.database import get_kbot_connection

from ... import avacont_bp
from ...common import json_utf8
from ..operatii import NoteC
from ..transport_cadre import calendar_work
from ..transport_cadre.catalog import NavetaError
from . import editii, evidenta, import_lista, preluare, stat
from .reguli import StatEroare

logger = logging.getLogger(__name__)
ROOT = "/api/avacont/stat-burse"
_NO_TABLE = 1146


def _connected(action, with_subunit):
    @wraps(action)
    def run():
        conn = None
        try:
            conn = get_kbot_connection(g.session.db_name)
            cursor = conn.cursor(dictionary=True)
            args = [conn, cursor]
            if with_subunit:
                sid = evidenta.whole(request.args.get("idsubunitate"), "idsubunitate", 1, 2147483647)
                NoteC.subunitate_pentru(cursor, None, sid)
                args.append(sid)
            return json_utf8(action(*args), 200)
        except (StatEroare, NavetaError, NoteC.NoteCEroare, partner_accounts.PartnerRefused) as error:
            _rollback(conn)
            return json_utf8({"error": str(error)}, getattr(error, "status", 400))
        except Exception as error:
            _rollback(conn)
            logger.exception("[avacont.stat_burse] %s", action.__name__)
            if getattr(error, "errno", None) == _NO_TABLE:
                return json_utf8({"error": "Tabelele statului de burse nu sunt create în această bază."}, 500)
            return json_utf8({"error": "Statul de burse nu este disponibil. Verificați jurnalul KBOT."}, 500)
        finally:
            if conn is not None:
                conn.close()
    return run


def _rollback(conn):
    if conn is not None:
        try:
            conn.rollback()
        except Exception:   # pragma: no cover - best effort, the first error is the one reported
            logger.warning("[avacont.stat_burse] rollback a esuat", exc_info=True)


def endpoint(action):
    return _connected(action, True)


def _body():
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        raise StatEroare("Datele trimise lipsesc.")
    return body


def _school_year():
    return evidenta.whole(request.args.get("an"), "an", 2000, 9998)


def _month():
    return (evidenta.whole(request.args.get("an"), "an", 2000, 9998), evidenta.whole(request.args.get("luna"), "luna", 1, 12))


@avacont_bp.get(ROOT + "/subunitati")
@require_session
def stat_burse_subunitati():
    def read(conn, cursor):
        cursor.execute("SELECT IdSubunitate, Denumire FROM TZ_Subunitati WHERE Activ = 1 ORDER BY Implicita DESC, Denumire")
        return [{"idSubunitate": row["IdSubunitate"], "denumire": row["Denumire"]} for row in cursor.fetchall()]
    return _connected(read, False)()


@avacont_bp.get(ROOT + "/context", endpoint="stat_burse_context")
@require_session
@endpoint
def context(conn, cursor, sid):
    year = _school_year()
    return {"anScolar": year, "luni": stat.months(cursor, sid, year),
            "clase": [evidenta.class_wire(r) for r in evidenta.classes(cursor, sid, year)],
            "banci": evidenta.banks(cursor, sid), "vacante": [evidenta.vacation_wire(r) for r in evidenta.vacations(cursor, year)]}


@avacont_bp.get(ROOT + "/valori", endpoint="stat_burse_valori")
@require_session
@endpoint
def values_register(conn, cursor, sid):
    year, month = _month()
    return editii.wire(editii.load(cursor), year, month)


@avacont_bp.get(ROOT + "/elevi", endpoint="stat_burse_elevi")
@require_session
@endpoint
def pupil_list(conn, cursor, sid):
    return evidenta.pupil_wires(cursor, sid, _school_year())


@avacont_bp.post(ROOT + "/elev", endpoint="stat_burse_elev")
@require_session
@endpoint
def pupil_save(conn, cursor, sid):
    key = evidenta.save_pupil(cursor, sid, _school_year(), _body(), partner_accounts.read_bic(cursor))
    conn.commit()
    return {"idElev": key}


@avacont_bp.post(ROOT + "/conditii", endpoint="stat_burse_conditii")
@require_session
@endpoint
def conditions_save(conn, cursor, sid):
    evidenta.save_conditions(cursor, sid, _school_year(), _body())
    conn.commit()
    return {"ok": True}


@avacont_bp.get(ROOT + "/absente", endpoint="stat_burse_absente_citire")
@require_session
@endpoint
def absence_list(conn, cursor, sid):
    year, month = _month()
    return [{"idElev": key, "nr": row["NrNemotivate"], "decizie": row["Decizie"] or "", "act": row["ActDecizie"] or ""}
            for key, row in evidenta.absences(cursor, sid, year, month).items()]


@avacont_bp.post(ROOT + "/absente", endpoint="stat_burse_absente_salvare")
@require_session
@endpoint
def absence_save(conn, cursor, sid):
    year, month = _month()
    evidenta.save_absences(cursor, sid, year, month, _body().get("randuri"))
    conn.commit()
    return {"ok": True}


@avacont_bp.post(ROOT + "/clasa", endpoint="stat_burse_clasa")
@require_session
@endpoint
def class_save(conn, cursor, sid):
    key = evidenta.save_class(cursor, sid, _school_year(), _body())
    conn.commit()
    return {"idClasa": key}


@avacont_bp.post(ROOT + "/vacante", endpoint="stat_burse_vacante")
@require_session
@endpoint
def vacation_save(conn, cursor, sid):
    year = _school_year()
    evidenta.save_vacations(cursor, year, _body().get("randuri"))
    conn.commit()
    return [evidenta.vacation_wire(r) for r in evidenta.vacations(cursor, year)]


@avacont_bp.post(ROOT + "/zile-libere", endpoint="stat_burse_zile_libere")
@require_session
@endpoint
def holidays_download(conn, cursor, sid):
    year = evidenta.whole(_body().get("an"), "an", 2000, 9998)
    count = calendar_work.download(cursor, year)
    conn.commit()
    return {"an": year, "numar": count}


@avacont_bp.post(ROOT + "/luna", endpoint="stat_burse_luna")
@require_session
@endpoint
def month_add(conn, cursor, sid):
    body = _body()
    key = stat.add_month(cursor, sid, _school_year(), evidenta.whole(body.get("an"), "an", 2000, 9998),
                         evidenta.whole(body.get("luna"), "luna", 1, 12))
    conn.commit()
    return {"idStat": key}


@avacont_bp.get(ROOT + "/stat", endpoint="stat_burse_stat")
@require_session
@endpoint
def statement(conn, cursor, sid):
    return stat.read(cursor, sid, evidenta.whole(request.args.get("idstat"), "idstat", 1, 2147483647))


def _stat_id(body):
    return evidenta.whole(body.get("idStat"), "idStat", 1, 2147483647)


@avacont_bp.post(ROOT + "/calculeaza", endpoint="stat_burse_calculeaza")
@require_session
@endpoint
def calculate(conn, cursor, sid):
    key = _stat_id(_body())
    stat.calculate(cursor, sid, key)
    conn.commit()
    return stat.read(cursor, sid, key)


@avacont_bp.post(ROOT + "/valideaza", endpoint="stat_burse_valideaza")
@require_session
@endpoint
def validate(conn, cursor, sid):
    key = _stat_id(_body())
    stat.validate(cursor, sid, key, g.session.username)
    conn.commit()
    return stat.read(cursor, sid, key)


@avacont_bp.post(ROOT + "/revizie", endpoint="stat_burse_revizie")
@require_session
@endpoint
def revision(conn, cursor, sid):
    body = _body()
    key = stat.new_revision(cursor, sid, _stat_id(body), evidenta.text(body.get("motiv"), 255, "Motivul"))
    conn.commit()
    return stat.read(cursor, sid, key)


@avacont_bp.get(ROOT + "/lista/din-burse", endpoint="stat_burse_din_burse")
@require_session
@endpoint
def list_from_accounting(conn, cursor, sid):
    return import_lista.from_accounting(cursor, sid, _school_year())


@avacont_bp.post(ROOT + "/lista/analizeaza", endpoint="stat_burse_analizeaza")
@require_session
@endpoint
def list_analyse(conn, cursor, sid):
    return import_lista.analyse(cursor, sid, _body().get("randuri"))


@avacont_bp.post(ROOT + "/lista/importa", endpoint="stat_burse_importa")
@require_session
@endpoint
def list_import(conn, cursor, sid):
    body = _body()
    result = import_lista.run(cursor, sid, _school_year(), body.get("randuri"), body.get("tipuri"))
    conn.commit()
    return result


def _takeover(body):
    role = str((getattr(g.session, "ctx", None) or {}).get("Role") or "").strip().lower()
    if role in ("secretar", "administrator"):
        raise StatEroare("Preluarea în «Burse» o face contabilul.", 403)
    ids = body.get("idStat")
    if not isinstance(ids, list) or not ids or len(ids) > 12:
        raise StatEroare("Alegeți lunile de preluat.")
    keys = sorted({evidenta.whole(value, "idStat", 1, 2147483647) for value in ids})
    return keys, evidenta.whole(body.get("an"), "an", 2000, 9998), evidenta.whole(body.get("luna"), "luna", 1, 12)


@avacont_bp.post(ROOT + "/preluare/previzualizare", endpoint="stat_burse_previzualizare")
@require_session
@endpoint
def takeover_preview(conn, cursor, sid):
    keys, year, month = _takeover(_body())
    return preluare.wire(*preluare.plan(cursor, sid, keys, year, month))


@avacont_bp.post(ROOT + "/preluare/confirma", endpoint="stat_burse_confirma")
@require_session
@endpoint
def takeover_commit(conn, cursor, sid):
    body = _body()
    keys, year, month = _takeover(body)
    result = preluare.commit(cursor, sid, keys, year, month, body.get("total") or 0)
    conn.commit()
    return result
