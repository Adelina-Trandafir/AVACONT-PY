# routes/forexe/sumar_angajamente_versiuni.py
"""
«Sumar angajamente» (slice 0097-14): the HISTORY of the list of active angajamente as FOREXE reports it.

The application reads the Excel of FOREXE after every connection and sends its lines here. The server keeps VERSIONS:
  * the list is exactly what the LAST version says  -> no new version; only that version's `UltimaVerificare` moves;
  * anything differs (a line added, a line gone, a figure or text of a line changed) -> a NEW version, the next
    `NrVersiune`, with ALL the lines.
`NrVersiune` counts CHANGES, never checks. Tables: sql/0097_14_sumar_angajamente_versiuni.sql.

Contracts
  POST /api/forexe/sumar-angajamente/versiuni
      in : { "linii": [ { "cod_angajament", "cod_indicator_ang", "descriere", "cod_indicator", "denumire_indicator",
                          "cod_program", "cod_sector", "cod_sursa", "data_creare", "data_derulare", "stare",
                          "credit_bugetar", "rezervari_definitive", "receptii", "plati" }, ... ] }
      out: { "schimbat": true|false, "versiune": { <version> } }       # the version the list is NOW (new or last)
  GET  /api/forexe/sumar-angajamente/versiuni
      out: { "versiuni": [ { <version> }, ... ] }                      # newest first
  GET  /api/forexe/sumar-angajamente/versiuni/<id_versiune>
      out: { "versiune": { <version> }, "linii": [ { <line> }, ... ] }

  <version> = { id_versiune, nr_versiune, data_versiune, ultima_verificare, nr_linii, adaugate, scoase, modificate, un }
  (dates as ISO text «YYYY-MM-DDTHH:MM:SS»).

THE COMPARISON. A line is the pair (cod_angajament, cod_indicator_ang), compared without regard to case. Two lists are
the same when they have the same pairs and, for each pair, the same texts and the same money (to the cent). The row
number of the Excel («Nr») is not stored: a line inserted above would shift every number and make a false change.
A refused input is never cut to fit: a text longer than its column, or the same pair twice, answers 400 naming it.

The base is the session's (g.session.db_name), never the request's.
"""
import hashlib
import json
import logging
from decimal import Decimal, ROUND_HALF_UP

from flask import request, g, current_app

from routes.auth.guard import require_session
from utils.database import get_kbot_connection

from . import forexe_bp

logger = logging.getLogger(__name__)

SQL_FILE = "sql/0097_14_sumar_angajamente_versiuni.sql"

# One unit has a few hundred active angajamente; past this the request is refused, not cut.
_MAX_LINII = 20000

# (field of the wire, column, maximum length): the text fields, in the order of the canonical form.
_TEXTE = (
    ("cod_angajament", "CodAngajament", 255),
    ("cod_indicator_ang", "CodIndicatorAng", 50),
    ("descriere", "Descriere", 500),
    ("cod_indicator", "CodIndicator", 50),
    ("denumire_indicator", "DenumireIndicator", 500),
    ("cod_program", "CodProgram", 50),
    ("cod_sector", "CodSector", 50),
    ("cod_sursa", "CodSursa", 50),
    ("data_creare", "DataCreare", 50),
    ("data_derulare", "DataDerulare", 50),
    ("stare", "Stare", 100),
)
# (field of the wire, column): the money fields, to the cent.
_BANI = (
    ("credit_bugetar", "CreditBugetar"),
    ("rezervari_definitive", "RezervariDefinitive"),
    ("receptii", "Receptii"),
    ("plati", "Plati"),
)
_COLOANE = [c for _, c, _ in _TEXTE] + [c for _, c in _BANI]

_UNITATE_BANI = Decimal("0.01")


class _Refuz(Exception):
    """An input the server will not store (answered 400, the message is for the operator)."""


def _json_utf8(payload, status):
    """JSON with LITERAL diacritics (ensure_ascii=False), like every route of the package."""
    body = json.dumps(payload, ensure_ascii=False)
    return current_app.response_class(body, status=status, mimetype="application/json")


def _iso(value):
    return value.isoformat(timespec="seconds") if value is not None else None


def _lipsesc_tabelele(exc):
    """errno 1146 = «table doesn't exist»: the SQL file was not applied on this database."""
    return getattr(exc, "errno", None) == 1146


def _raspuns_lipsa_tabele():
    return _json_utf8(
        {"error": "Istoricul sumarului angajamentelor nu poate fi păstrat: tabelele lipsesc din baza de date. "
                  f"Rulați {SQL_FILE}."}, 409)


def _bani(valoare, camp, pozitie):
    try:
        if valoare is None or valoare == "":
            return Decimal("0.00")
        return Decimal(str(valoare)).quantize(_UNITATE_BANI, rounding=ROUND_HALF_UP)
    except Exception:
        raise _Refuz(f"Linia {pozitie}: «{camp}» nu este o sumă validă ({valoare!r}).")


def _curata(brute):
    """The lines of the request as dicts keyed by column name, validated; the order of the request is kept."""
    if not isinstance(brute, list):
        raise _Refuz("Lipsește lista «linii».")
    if len(brute) > _MAX_LINII:
        raise _Refuz(f"Prea multe linii într-o cerere ({len(brute)}; maximum {_MAX_LINII}).")
    linii = []
    vazute = set()
    for pozitie, rand in enumerate(brute, start=1):
        if not isinstance(rand, dict):
            raise _Refuz(f"Linia {pozitie} nu este un obiect.")
        linie = {}
        for camp, coloana, maxim in _TEXTE:
            text = str(rand.get(camp) or "").strip()
            if len(text) > maxim:
                raise _Refuz(f"Linia {pozitie}: «{camp}» are {len(text)} caractere; maximum {maxim}.")
            linie[coloana] = text
        for camp, coloana in _BANI:
            linie[coloana] = _bani(rand.get(camp), camp, pozitie)
        if not linie["CodAngajament"] or not linie["CodIndicatorAng"]:
            raise _Refuz(f"Linia {pozitie}: lipsesc codul angajamentului sau indicatorul angajamentului.")
        cheie = (linie["CodAngajament"].upper(), linie["CodIndicatorAng"].upper())
        if cheie in vazute:
            raise _Refuz(f"Linia {pozitie}: perechea {linie['CodAngajament']} / {linie['CodIndicatorAng']} apare de două ori.")
        vazute.add(cheie)
        linii.append(linie)
    return linii


def _cheie(linie):
    return (linie["CodAngajament"].upper(), linie["CodIndicatorAng"].upper())


def _valori(linie):
    """What a line says, as a comparable tuple (texts as they are, money to the cent as text)."""
    return tuple(f"{linie[c]:.2f}" if isinstance(linie[c], Decimal) else linie[c] for c in _COLOANE)


def _amprenta(linii):
    """SHA-256 of the canonical content: lines sorted by key, fields and lines separated by control characters."""
    h = hashlib.sha256()
    h.update(str(len(linii)).encode("utf-8"))
    for linie in sorted(linii, key=_cheie):
        h.update(b"\x1e")
        h.update("\x1f".join(_valori(linie)).encode("utf-8"))
    return h.hexdigest()


def _diferente(vechi, noi):
    """(added, removed, modified) of the new lines against the previous version's (dicts of key -> values)."""
    adaugate = sum(1 for k in noi if k not in vechi)
    scoase = sum(1 for k in vechi if k not in noi)
    modificate = sum(1 for k, v in noi.items() if k in vechi and vechi[k] != v)
    return adaugate, scoase, modificate


_SELECT_VERSIUNE = ("SELECT IdVersiune, NrVersiune, DataVersiune, UltimaVerificare, NrLinii, Adaugate, Scoase, Modificate, UN "
                    "FROM FX_SumarAng_Versiuni ")


def _versiune_json(r):
    return {
        "id_versiune": int(r[0]), "nr_versiune": int(r[1]),
        "data_versiune": _iso(r[2]), "ultima_verificare": _iso(r[3]),
        "nr_linii": int(r[4]), "adaugate": int(r[5]), "scoase": int(r[6]), "modificate": int(r[7]),
        "un": r[8] or "",
    }


def _linie_json(r):
    out = {}
    for i, (camp, _, _) in enumerate(_TEXTE):
        out[camp] = r[i] if r[i] is not None else ""
    for j, (camp, _) in enumerate(_BANI):
        out[camp] = float(r[len(_TEXTE) + j] or 0)
    return out


def _rollback(conn):
    if conn is None:
        return
    try:
        conn.rollback()
    except Exception:
        # A rollback on a dead connection has nothing left to undo; the REAL error is the one being reported.
        logger.warning("[forexe.sumar-versiuni] rollback failed after the error below", exc_info=True)


@forexe_bp.route("/api/forexe/sumar-angajamente/versiuni", methods=["POST"])
@require_session
def post_sumar_versiune():
    """Stores the list as a new version when it differs from the last one; otherwise only marks the last one as checked now."""
    sarcina = request.get_json(silent=True) or {}
    try:
        linii = _curata(sarcina.get("linii"))
    except _Refuz as e:
        return _json_utf8({"error": str(e)}, 400)

    amprenta = _amprenta(linii)
    db_name = g.session.db_name
    un = str(g.session.username or "")[:128]
    conn = None
    try:
        conn = get_kbot_connection(db_name)
        conn.start_transaction()
        cursor = conn.cursor(buffered=True)

        # The last version, locked: two connections finishing together cannot both decide «changed» on the same base.
        cursor.execute("SELECT IdVersiune, NrVersiune, Amprenta FROM FX_SumarAng_Versiuni "
                       "ORDER BY NrVersiune DESC LIMIT 1 FOR UPDATE")
        ultima = cursor.fetchone()

        if ultima is not None and ultima[2] == amprenta:
            # Nothing changed: the version number stays; only the date of the last check moves.
            cursor.execute("UPDATE FX_SumarAng_Versiuni SET UltimaVerificare = NOW() WHERE IdVersiune = %s", (ultima[0],))
            cursor.execute(_SELECT_VERSIUNE + "WHERE IdVersiune = %s", (ultima[0],))
            versiune = _versiune_json(cursor.fetchone())
            conn.commit()
            logger.info("[forexe.sumar-versiuni] %s: v%s neschimbata (%s linii)", db_name, versiune["nr_versiune"], len(linii))
            return _json_utf8({"schimbat": False, "versiune": versiune}, 200)

        # Changed (or the first ever): what differs from the previous version, for the tooltip of the node.
        vechi = {}
        if ultima is not None:
            cursor.execute("SELECT " + ", ".join(_COLOANE) + " FROM FX_SumarAng_Linii WHERE IdVersiune = %s", (ultima[0],))
            for r in cursor.fetchall():
                linie = dict(zip(_COLOANE, r))
                vechi[_cheie(linie)] = _valori(linie)
        noi = {_cheie(l): _valori(l) for l in linii}
        adaugate, scoase, modificate = _diferente(vechi, noi)
        numar = (int(ultima[1]) + 1) if ultima is not None else 1

        cursor.execute(
            "INSERT INTO FX_SumarAng_Versiuni (NrVersiune, NrLinii, Adaugate, Scoase, Modificate, Amprenta, UN) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (numar, len(linii), adaugate, scoase, modificate, amprenta, un or None))
        id_versiune = cursor.lastrowid
        if linii:
            cursor.executemany(
                "INSERT INTO FX_SumarAng_Linii (IdVersiune, " + ", ".join(_COLOANE) + ") VALUES (%s, "
                + ", ".join(["%s"] * len(_COLOANE)) + ")",
                [(id_versiune,) + tuple(l[c] for c in _COLOANE) for l in linii])
        cursor.execute(_SELECT_VERSIUNE + "WHERE IdVersiune = %s", (id_versiune,))
        versiune = _versiune_json(cursor.fetchone())
        conn.commit()
        logger.info("[forexe.sumar-versiuni] %s: v%s noua (%s linii: +%s -%s ~%s)", db_name, numar, len(linii),
                    adaugate, scoase, modificate)
        return _json_utf8({"schimbat": True, "versiune": versiune}, 200)
    except Exception as e:
        _rollback(conn)
        if _lipsesc_tabelele(e):
            return _raspuns_lipsa_tabele()
        # No swallowing: a database error returns its reason, never an answer that would read as «stored».
        logger.error(f"[forexe.sumar-versiuni] {e}", exc_info=True)
        return _json_utf8({"error": f"Eroare la păstrarea versiunii sumarului angajamentelor: {e}"}, 500)
    finally:
        if conn is not None:
            conn.close()


@forexe_bp.route("/api/forexe/sumar-angajamente/versiuni", methods=["GET"])
@require_session
def get_sumar_versiuni():
    """The versions, newest first."""
    conn = None
    try:
        conn = get_kbot_connection(g.session.db_name)
        cursor = conn.cursor(buffered=True)
        cursor.execute(_SELECT_VERSIUNE + "ORDER BY NrVersiune DESC")
        return _json_utf8({"versiuni": [_versiune_json(r) for r in cursor.fetchall()]}, 200)
    except Exception as e:
        if _lipsesc_tabelele(e):
            return _raspuns_lipsa_tabele()
        logger.error(f"[forexe.sumar-versiuni] {e}", exc_info=True)
        return _json_utf8({"error": f"Eroare la citirea versiunilor sumarului angajamentelor: {e}"}, 500)
    finally:
        if conn is not None:
            conn.close()


@forexe_bp.route("/api/forexe/sumar-angajamente/versiuni/<int:id_versiune>", methods=["GET"])
@require_session
def get_sumar_versiune(id_versiune):
    """One version with all its lines."""
    conn = None
    try:
        conn = get_kbot_connection(g.session.db_name)
        cursor = conn.cursor(buffered=True)
        cursor.execute(_SELECT_VERSIUNE + "WHERE IdVersiune = %s", (id_versiune,))
        r = cursor.fetchone()
        if r is None:
            return _json_utf8({"error": "Versiunea cerută nu există."}, 404)
        cursor.execute("SELECT " + ", ".join(_COLOANE) + " FROM FX_SumarAng_Linii WHERE IdVersiune = %s "
                       "ORDER BY CodAngajament, CodIndicatorAng", (id_versiune,))
        return _json_utf8({"versiune": _versiune_json(r), "linii": [_linie_json(x) for x in cursor.fetchall()]}, 200)
    except Exception as e:
        if _lipsesc_tabelele(e):
            return _raspuns_lipsa_tabele()
        logger.error(f"[forexe.sumar-versiuni] {e}", exc_info=True)
        return _json_utf8({"error": f"Eroare la citirea versiunii sumarului angajamentelor: {e}"}, 500)
    finally:
        if conn is not None:
            conn.close()
