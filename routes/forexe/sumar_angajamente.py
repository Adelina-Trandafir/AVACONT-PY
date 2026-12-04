# routes/forexe/sumar_angajamente.py
"""
«Sumar angajamente» (slice 0097-14): what K-BOT holds for a LIST of angajamente, so the window can put it
next to what FOREXE says (the «Informatii complete angajamente active» export, read by the application).

Contract (POST /api/forexe/sumar-angajamente):
    in : { "coduri": ["AAB2EMRR65G", ...] }
    out: { "gasite": ["AAB2EMRR65G", ...],        # the codes that exist in FX_Angajamente
           "randuri": [ { "cod_angajament", "cod_indicator" (AAB, AA2, ...), "id_clsf", "clsf",
                          "buget_kbot" | null,     # the budget of the classification TODAY
                          "total_rezervari", "total_receptii", "total_plati" }, ... ] }

THE BUDGET: the same figure the DDF and the «Verificare buget FOREXE» window use -- `budget_on_day` (budget_on_day.py):
the LATEST budget version of the year (the one with the greatest `DataInceput` up to today, not the first) plus
every rectification dated from that version on. `null` = no version covers today; the window says so, it does not
invent a zero.

THE TOTALS: the same sums the «Sumar» view shows (sumar.py), per (angajament, indicator):
    rezervari = SUM(FX_Rezervari.R_Valoare)
    receptii  = SUM(FX_Receptii.DIF), the lines of a DELETED reception left out
    plati     = SUM(FX_Plati.Suma)
Nothing is filtered by year or source: the angajament is read whole, like FOREXE's export (an «an curent» /
«ani precedenti» split exists only on FOREXE's side).

READ ONLY. The base is the session's (g.session.db_name), never the request's.
"""
import json
import logging
from datetime import date

from flask import request, g, current_app

from routes.auth.guard import require_session
from utils.database import get_kbot_connection

from . import forexe_bp
from .budget_on_day import BudgetByDay
from .prelucrare_helpers import fara_receptii_sterse

logger = logging.getLogger(__name__)

# A reasonable ceiling: one unit has a few hundred active angajamente. Past it the request is refused, not cut.
_MAX_CODURI = 5000


def _json_utf8(payload, status):
    """JSON with LITERAL diacritics (ensure_ascii=False), like every route of the package."""
    body = json.dumps(payload, ensure_ascii=False)
    return current_app.response_class(body, status=status, mimetype="application/json")


def _num(value):
    return float(value) if value is not None else 0.0


def _in_clause(count):
    return ",".join(["%s"] * count)


def _sql_randuri(count):
    marks = _in_clause(count)
    return (
        "SELECT I.CodAngajament, I.CodIndicator, I.IdClsf, "
        "(SELECT C.Clsf FROM Clasificatii C WHERE C.IDClsf = I.IdClsf LIMIT 1) AS Clsf, "
        "COALESCE(aggRez.TotalRezervari, 0) AS TotalRezervari, "
        "COALESCE(aggRec.TotalReceptii, 0)  AS TotalReceptii, "
        "COALESCE(aggPlati.TotalPlati, 0)   AS TotalPlati "
        "FROM FX_Indicatori I "
        "LEFT JOIN (SELECT CodAngajament, CodIndicator, SUM(R_Valoare) AS TotalRezervari "
        f"           FROM FX_Rezervari WHERE CodAngajament IN ({marks}) "
        "           GROUP BY CodAngajament, CodIndicator) aggRez "
        "       ON aggRez.CodAngajament = I.CodAngajament AND aggRez.CodIndicator = I.CodIndicator "
        "LEFT JOIN (SELECT FR.CodAngajament, FR.CodIndicator, SUM(FR.DIF) AS TotalReceptii "
        "           FROM FX_Receptii FR LEFT JOIN FX_Receptii_H H ON H.IDRH = FR.IDRH "
        f"           WHERE FR.CodAngajament IN ({marks}) AND (H.IDRH IS NULL OR " + fara_receptii_sterse("H") + ") "
        "           GROUP BY FR.CodAngajament, FR.CodIndicator) aggRec "
        "       ON aggRec.CodAngajament = I.CodAngajament AND aggRec.CodIndicator = I.CodIndicator "
        "LEFT JOIN (SELECT CodAngajament, CodIndicator, SUM(Suma) AS TotalPlati "
        f"           FROM FX_Plati WHERE CodAngajament IN ({marks}) "
        "           GROUP BY CodAngajament, CodIndicator) aggPlati "
        "       ON aggPlati.CodAngajament = I.CodAngajament AND aggPlati.CodIndicator = I.CodIndicator "
        f"WHERE I.CodAngajament IN ({marks}) "
        "ORDER BY I.CodAngajament, I.CodIndicator"
    )


@forexe_bp.route("/api/forexe/sumar-angajamente", methods=["POST"])
@require_session
def post_sumar_angajamente():
    """K-BOT's figures for the angajamente asked for (see the head of the file)."""
    sarcina = request.get_json(silent=True) or {}
    brute = sarcina.get("coduri")
    if not isinstance(brute, list):
        return _json_utf8({"error": "Lipsește lista «coduri»."}, 400)

    coduri = []
    vazute = set()
    for cod in brute:
        text = str(cod or "").strip()
        if text and text not in vazute:
            vazute.add(text)
            coduri.append(text)
    if not coduri:
        return _json_utf8({"gasite": [], "randuri": []}, 200)
    if len(coduri) > _MAX_CODURI:
        return _json_utf8({"error": f"Prea multe angajamente într-o cerere ({len(coduri)}; maximum {_MAX_CODURI})."}, 400)

    db_name = g.session.db_name
    conn = None
    try:
        conn = get_kbot_connection(db_name)
        cursor = conn.cursor()

        cursor.execute(f"SELECT CodAngajament FROM FX_Angajamente WHERE CodAngajament IN ({_in_clause(len(coduri))})",
                       tuple(coduri))
        gasite = [r[0] for r in cursor.fetchall()]

        # The four IN lists, in the order they appear in the SQL: rezervari, receptii, plati, the outer filter.
        cursor.execute(_sql_randuri(len(coduri)), tuple(coduri) * 4)
        citite = cursor.fetchall()

        # budget_on_day wants dict rows; a second cursor, so the first one is not disturbed.
        cursor_buget = conn.cursor(dictionary=True, buffered=True)
        buget = BudgetByDay(cursor_buget)
        azi = date.today()

        randuri = []
        for (cod_ang, cod_indicator, id_clsf, clsf, total_rez, total_rec, total_plati) in citite:
            valoare = buget.value(id_clsf, azi) if id_clsf else None
            randuri.append({
                "cod_angajament": cod_ang,
                "cod_indicator": cod_indicator,
                "id_clsf": int(id_clsf) if id_clsf else 0,
                "clsf": clsf or "",
                "buget_kbot": valoare,
                "total_rezervari": _num(total_rez),
                "total_receptii": _num(total_rec),
                "total_plati": _num(total_plati),
            })

        logger.info("[forexe.sumar-angajamente] %s: %s coduri -> %s gasite, %s randuri",
                    db_name, len(coduri), len(gasite), len(randuri))
        return _json_utf8({"gasite": gasite, "randuri": randuri}, 200)
    except Exception as e:
        # No swallowing: a database error returns its reason, never an empty answer that would read as «all fine».
        logger.error(f"[forexe.sumar-angajamente] {e}", exc_info=True)
        return _json_utf8({"error": f"Eroare la citirea sumarului angajamentelor: {e}"}, 500)
    finally:
        if conn is not None:
            conn.close()
