# routes/forexe/finantare_buget_trim.py
"""
The history of the budget versions downloaded from finantare.org (slices ORG0-02, AV25-01, AV25-06): tables ORG_Buget, ORG_BugetCheltuiala,
ORG_BugetVenit (sql/ORG0_02, sql/AV25_01). Every line holds four quarters (Trim1..4), which mean:
  - INITIAL version: the whole budget («Download Excel» of the site);
  - RECTIFICARE version (slice AV25-06): only what the rectification CHANGED, the influences («Download influente excel»), signed.
The columns CodProgBug, Sect, CbAn0.. of the old XML history were removed (sql/AV25_06_org_scoate_coloane_xml.sql).

    GET  /api/forexe/finantare/bugete-trim   {"cui_unitate", "versiuni": [ {id_finantare, denumire, data_text, data, motiv, tip, an, nr_linii} ]}
                                             only the versions whose quarters are saved (ORG_Buget.DataVersiune is not NULL)
    GET  /api/forexe/finantare/bugete-trim/linii?an=2026   (slice AV25-07)
                                             {"versiuni": [ {id_finantare, denumire, data_text, data, motiv, tip,
                                                             "linii": [ {venit, id, ss, clsf, denumire, trim1..4} ]} ]}
                                             id = IdClsf, or IdClsfV on a revenue line; the amounts as text or null
    POST /api/forexe/finantare/bugete-trim   one version: {"id_finantare", "denumire", "data_text", "data", "motiv", "tip", "cui_unitate",
                                                           "linii": [ {sursa, cf, ce, trim1..4} ]}
                                             -> {"salvat": true} or {"salvat": false, "existent": true}

Rules:
  - a version is saved only into the unit it belongs to (the file's CodFiscal must be the unit's own code), else 409 ALTA_UNITATE;
  - the quarters of a version are written once, whole, in one transaction (a version already in ORG_Buget without its quarters is
    completed IN PLACE, nothing is deleted or recreated); a version that is not there is inserted;
  - every line links to the nomenclator ONLY by key, which must match exactly ONE row: an expense line (economic code present) to
    Clasificatii.IDClsf by SS (sector + source), ClsfF, ClsfE, among the units of that sector+source and of the year of the version;
    a revenue line (no economic code) to Clasificatii_Venituri.IdClsfV by SS, Capitol, SubCapitol, Paragraf. A line with none or several
    refuses the whole version (409 CLASIFICATIE_LIPSA), naming every such line;
  - in a version that already has its lines, a classification must have ONE line there and ONE line in the Excel to be completed;
    otherwise the version is refused (409 LINII_DUBLE), naming it: nothing is guessed.
Amounts travel as text or null, so no money value passes through a float; an amount the file does not give stays NULL.
"""
import logging
from datetime import date
from decimal import Decimal, InvalidOperation

from flask import g, request

from routes.auth.guard import require_session
from utils.current_source import UNITS_SQL
from utils.database import get_kbot_connection
from utils.partner_accounts import normalize_cui, unit_cui

from . import forexe_bp
from .ddf_flux_core import json_utf8
from .finantare_cont import _refuza_rol

logger = logging.getLogger(__name__)

_SQL_CLSF = (
    "SELECT IDClsf FROM Clasificatii WHERE SS = %s AND ClsfF = %s AND ClsfE = %s AND IdUnitate IN "
    "(SELECT IdUnitate FROM " + UNITS_SQL + " U WHERE SursaSector = %s AND An = %s AND Ascuns = 0 AND Proiect = 0)"
)
_SQL_CLSF_VENIT = (
    "SELECT IdClsfV FROM Clasificatii_Venituri WHERE SS = %s AND Capitol = %s AND SubCapitol = %s AND Paragraf = %s"
)


class _Refuz(ValueError):
    """A request the server will not write; the text is for the operator."""


def _text(valoare, limita, nume):
    text = str(valoare or "").strip()
    if len(text) > limita:
        raise _Refuz("Câmpul «%s» este prea lung (%d caractere, cel mult %d)." % (nume, len(text), limita))
    return text


def _intreg(valoare, nume):
    try:
        numar = int(str(valoare).strip())
    except (TypeError, ValueError) as err:
        raise _Refuz("Câmpul «%s» lipsește sau nu este un număr." % nume) from err
    if numar <= 0:
        raise _Refuz("Câmpul «%s» trebuie să fie un număr pozitiv." % nume)
    return numar


def _suma(valoare, nume):
    if valoare is None or str(valoare).strip() == "":
        return None
    try:
        suma = Decimal(str(valoare).strip())
    except InvalidOperation as err:
        raise _Refuz("Suma «%s» din «%s» nu este un număr." % (valoare, nume)) from err
    if not suma.is_finite():
        raise _Refuz("Suma «%s» din «%s» nu este un număr." % (valoare, nume))
    return suma

_TRIM = ("trim1", "trim2", "trim3", "trim4")
_COLOANE_SUME = ("Trim1", "Trim2", "Trim3", "Trim4")

# The sector the robot works on (FinantareBugetRobot.Sector in the client): the source letter of a line is added to it.
_SECTOR = "02"

# The demo database works with the finantare.org account of another unit on purpose: its files are not checked against the unit's code.
_BAZA_DEMO = "000_DEMO"


def _are_coloanele(cursor, db_name):
    """True when the script AV25_01 ran on this database (the three tables of ORG0_02 and the new columns)."""
    cursor.execute(
        "SELECT COUNT(*) FROM information_schema.COLUMNS WHERE TABLE_SCHEMA = %s AND ("
        "(TABLE_NAME = 'ORG_Buget' AND COLUMN_NAME IN ('DataVersiune', 'Motiv', 'Tip')) OR "
        "(TABLE_NAME IN ('ORG_BugetCheltuiala', 'ORG_BugetVenit') AND COLUMN_NAME IN ('Trim1', 'Trim4')))",
        (db_name,))
    return cursor.fetchall()[0][0] == 7


def _fara_coloanele():
    return json_utf8({"error": "Coloanele pentru trimestre nu există pe această unitate "
                               "(scriptul AV25_01 nu a ajuns pe baza unității)."}, 409)


def _citeste_linie(brut, pozitie):
    if not isinstance(brut, dict):
        raise _Refuz("Linia %d din fișier nu poate fi citită." % pozitie)
    linie = {"sursa": _text(brut.get("sursa"), 5, "sursa"), "cf": _text(brut.get("cf"), 20, "cf"),
             "ce": _text(brut.get("ce"), 20, "ce")}
    if not linie["sursa"] or not linie["cf"]:
        raise _Refuz("Linia %d din fișier nu are sursa sau codul funcțional." % pozitie)
    for nume in _TRIM:
        linie[nume] = _suma(brut.get(nume), nume)
    return linie


def _cheie_linie(cursor, linie, an):
    """(is_revenue, key, why): key is None when the line has no single classification."""
    ss = _SECTOR + linie["sursa"]
    venit = not linie["ce"]
    parti = linie["cf"].split(".")
    if venit:
        if len(parti) != 3:
            return venit, None, "%s venit %s: cod funcțional neobișnuit" % (ss, linie["cf"])
        cursor.execute(_SQL_CLSF_VENIT, (ss, parti[0], parti[1], parti[2]))
        eticheta = "%s venit %s" % (ss, linie["cf"])
        nomenclator = "Clasificații venituri"
    else:
        cursor.execute(_SQL_CLSF, (ss, linie["cf"].replace(".", ""), linie["ce"].replace(".", ""), ss, an))
        eticheta = "%s %s / %s" % (ss, linie["cf"], linie["ce"])
        nomenclator = "Clasificații (anul %d)" % an
    randuri = cursor.fetchall()
    if len(randuri) == 1:
        return venit, int(randuri[0][0]), None
    if not randuri:
        return venit, None, "%s: nu există în %s" % (eticheta, nomenclator)
    return venit, None, "%s: se potrivește cu %d rânduri din %s" % (eticheta, len(randuri), nomenclator)


def _tabela(venit):
    return ("ORG_BugetVenit", "IdClsfV") if venit else ("ORG_BugetCheltuiala", "IdClsf")


@forexe_bp.route("/api/forexe/finantare/bugete-trim", methods=["GET"])
@require_session
def get_finantare_bugete_trim():
    """The versions whose quarters are saved, with the unit's own fiscal code."""
    refuz = _refuza_rol()
    if refuz is not None:
        return refuz
    db_name = g.session.db_name
    conn = None
    try:
        conn = get_kbot_connection(db_name)
        if not _are_coloanele(conn.cursor(), db_name):
            return _fara_coloanele()
        cursor = conn.cursor(dictionary=True)
        cursor.execute(
            "SELECT B.IdBugetFinantare, B.Denumire, B.DataText, B.DataVersiune, B.Motiv, B.Tip, B.An, "
            "(SELECT COUNT(*) FROM ORG_BugetCheltuiala C WHERE C.IdOrgBuget = B.IdOrgBuget) "
            "+ (SELECT COUNT(*) FROM ORG_BugetVenit V WHERE V.IdOrgBuget = B.IdOrgBuget) AS NrLinii "
            "FROM ORG_Buget B WHERE B.DataVersiune IS NOT NULL ORDER BY B.DataVersiune DESC, B.IdBugetFinantare DESC")
        versiuni = [{"id_finantare": int(r["IdBugetFinantare"]), "denumire": r["Denumire"], "data_text": r["DataText"],
                     "data": r["DataVersiune"].isoformat(), "motiv": r["Motiv"], "tip": r["Tip"], "an": int(r["An"]),
                     "nr_linii": int(r["NrLinii"])} for r in cursor.fetchall()]
        return json_utf8({"cui_unitate": unit_cui(cursor, db_name), "versiuni": versiuni}, 200)
    except Exception as e:
        logger.error("[forexe.finantare_buget_trim] GET: %s", e, exc_info=True)
        return json_utf8({"error": "Lista bugetelor cu trimestre nu a putut fi citită."}, 500)
    finally:
        if conn is not None:
            conn.close()


_SQL_VERSIUNI_AN = (
    "SELECT IdOrgBuget, IdBugetFinantare, Denumire, DataText, DataVersiune, Motiv, Tip, TipBug FROM ORG_Buget "
    "WHERE DataVersiune IS NOT NULL AND An = %s ORDER BY DataVersiune, IdBugetFinantare"
)
_SQL_LINII_CHELTUIALA = (
    "SELECT L.IdOrgBuget, L.IdClsf AS Id, C.SS AS SS, C.Clsf AS Clsf, C.Denumire, L.Trim1, L.Trim2, L.Trim3, L.Trim4 "
    "FROM ORG_BugetCheltuiala L JOIN ORG_Buget B ON B.IdOrgBuget = L.IdOrgBuget "
    "JOIN Clasificatii C ON C.IDClsf = L.IdClsf "
    "WHERE B.DataVersiune IS NOT NULL AND B.An = %s ORDER BY C.SS, C.Clsf"
)
_SQL_LINII_VENIT = (
    "SELECT L.IdOrgBuget, L.IdClsfV AS Id, C.SS AS SS, CONCAT_WS('.', C.Capitol, C.SubCapitol, C.Paragraf) AS Clsf, "
    "C.Denumire, L.Trim1, L.Trim2, L.Trim3, L.Trim4 "
    "FROM ORG_BugetVenit L JOIN ORG_Buget B ON B.IdOrgBuget = L.IdOrgBuget "
    "JOIN Clasificatii_Venituri C ON C.IdClsfV = L.IdClsfV "
    "WHERE B.DataVersiune IS NOT NULL AND B.An = %s ORDER BY C.SS, C.Capitol, C.SubCapitol, C.Paragraf"
)


@forexe_bp.route("/api/forexe/finantare/bugete-trim/linii", methods=["GET"])
@require_session
def get_finantare_bugete_trim_linii():
    """The saved versions of one year with their lines (slice AV25-07): what the window of finantare.org shows."""
    refuz = _refuza_rol()
    if refuz is not None:
        return refuz
    db_name = g.session.db_name
    conn = None
    try:
        an = _intreg(request.args.get("an"), "an")
        conn = get_kbot_connection(db_name)
        if not _are_coloanele(conn.cursor(), db_name):
            return _fara_coloanele()
        cursor = conn.cursor(dictionary=True)
        cursor.execute(_SQL_VERSIUNI_AN, (an,))
        versiuni = []
        dupa_id = {}
        for r in cursor.fetchall():
            versiune = {"id_finantare": int(r["IdBugetFinantare"]), "denumire": r["Denumire"], "data_text": r["DataText"],
                        "data": r["DataVersiune"].isoformat(), "motiv": r["Motiv"], "tip": r["Tip"], "fel": r["TipBug"],
                        "linii": []}
            versiuni.append(versiune)
            dupa_id[int(r["IdOrgBuget"])] = versiune
        for venit, sql in ((False, _SQL_LINII_CHELTUIALA), (True, _SQL_LINII_VENIT)):
            cursor.execute(sql, (an,))
            for r in cursor.fetchall():
                linie = {"venit": venit, "id": int(r["Id"]), "ss": r["SS"], "clsf": r["Clsf"], "denumire": r["Denumire"]}
                for nume, coloana in zip(_TRIM, _COLOANE_SUME):
                    linie[nume] = None if r[coloana] is None else str(r[coloana])
                dupa_id[int(r["IdOrgBuget"])]["linii"].append(linie)
        return json_utf8({"versiuni": versiuni}, 200)
    except _Refuz as e:
        return json_utf8({"error": str(e)}, 400)
    except Exception as e:
        logger.error("[forexe.finantare_buget_trim] GET linii: %s", e, exc_info=True)
        return json_utf8({"error": "Versiunile de buget salvate nu au putut fi citite."}, 500)
    finally:
        if conn is not None:
            conn.close()


def _planifica(cursor, id_buget, chei):
    """
    For a version that already has its lines: the id of the line to update for each key, or None to insert one.
    Returns (plan, probleme); a classification with several lines (in the table or in the Excel) is a problem.
    """
    in_excel = {}
    for venit, cheie, _linie in chei:
        in_excel[(venit, cheie)] = in_excel.get((venit, cheie), 0) + 1
    plan = {}
    probleme = []
    for (venit, cheie), cate in in_excel.items():
        tabela, coloana = _tabela(venit)
        cursor.execute("SELECT IdLinie FROM %s WHERE IdOrgBuget = %%s AND %s = %%s" % (tabela, coloana), (id_buget, cheie))
        existente = [int(r[0]) for r in cursor.fetchall()]
        if not existente:
            plan[(venit, cheie)] = None
        elif len(existente) == 1 and cate == 1:
            plan[(venit, cheie)] = existente[0]
        else:
            probleme.append("clasificația cu cheia %d (%s): %d linii în versiunea salvată, %d în Excel"
                            % (cheie, "venit" if venit else "cheltuială", len(existente), cate))
    return plan, probleme


@forexe_bp.route("/api/forexe/finantare/bugete-trim", methods=["POST"])
@require_session
def post_finantare_buget_trim():
    """Saves the quarters of ONE version, whole or not at all. A version whose quarters are saved is left as it is."""
    refuz = _refuza_rol()
    if refuz is not None:
        return refuz
    corp = request.get_json(silent=True) or {}
    db_name = g.session.db_name
    conn = None
    try:
        id_finantare = _intreg(corp.get("id_finantare"), "id_finantare")
        denumire = _text(corp.get("denumire"), 255, "denumire")
        data_text = _text(corp.get("data_text"), 50, "data_text")
        motiv = _text(corp.get("motiv"), 255, "motiv")
        tip = _text(corp.get("tip"), 30, "tip")
        if not denumire or not data_text:
            raise _Refuz("Versiunea nu are denumire sau dată.")
        try:
            data_versiune = date.fromisoformat(str(corp.get("data") or ""))
        except ValueError as err:
            raise _Refuz("Data versiunii lipsește sau nu este o dată.") from err
        # What the file holds («influente» / «total»), kept in ORG_Buget.TipBug (slice AV25-07).
        fel = _text(corp.get("fel"), 10, "fel")
        if fel not in ("", "influente", "total"):
            raise _Refuz("Câmpul «fel» nu este cunoscut: «%s»." % fel)
        brute = corp.get("linii")
        if not isinstance(brute, list) or not brute:
            raise _Refuz("Fișierul versiunii nu are nicio linie de buget.")
        linii = [_citeste_linie(brut, i) for i, brut in enumerate(brute, start=1)]
        cui_fisier = normalize_cui(corp.get("cui_unitate"))

        conn = get_kbot_connection(db_name)
        cursor = conn.cursor()
        if not _are_coloanele(cursor, db_name):
            return _fara_coloanele()
        cui_unitate = unit_cui(conn.cursor(dictionary=True), db_name)
        verifica_unitatea = db_name != _BAZA_DEMO
        if verifica_unitatea and not cui_unitate:
            return json_utf8({"error": "Unitatea nu are cod fiscal în datele ei, deci nu se poate verifica al cui este bugetul.",
                              "reason": "ALTA_UNITATE"}, 409)
        if verifica_unitatea and cui_fisier != cui_unitate:
            return json_utf8({"error": "Bugetul este al altei unități și nu s-a salvat: în fișier CUI %s, iar unitatea în care "
                                       "sunteți are CUI %s." % (cui_fisier or "lipsă", cui_unitate),
                              "reason": "ALTA_UNITATE"}, 409)
        cursor.execute("SELECT IdOrgBuget, DataVersiune FROM ORG_Buget WHERE IdBugetFinantare = %s", (id_finantare,))
        gasit = cursor.fetchall()
        if gasit and gasit[0][1] is not None:
            return json_utf8({"salvat": False, "existent": True}, 200)
        id_buget = int(gasit[0][0]) if gasit else None

        # Every key is found before anything is written, so the refusal names all the lines at once.
        chei = []
        probleme = []
        for linie in linii:
            venit, cheie, de_ce = _cheie_linie(cursor, linie, data_versiune.year)
            if cheie is None:
                probleme.append(de_ce)
            else:
                chei.append((venit, cheie, linie))
        if probleme:
            return json_utf8({"error": "Versiunea nu a fost salvată, linii fără o singură clasificație:\n"
                                       + "\n".join(sorted(set(probleme))),
                              "reason": "CLASIFICATIE_LIPSA"}, 409)
        plan = {}
        if id_buget is not None:
            plan, probleme = _planifica(cursor, id_buget, chei)
            if probleme:
                return json_utf8({"error": "Versiunea nu a fost salvată, linii care nu se pot potrivi una la una:\n"
                                           + "\n".join(sorted(set(probleme))),
                                  "reason": "LINII_DUBLE"}, 409)

        if id_buget is None:
            cursor.execute(
                "INSERT INTO ORG_Buget (IdBugetFinantare, Denumire, DataText, An, CuiIp, DataVersiune, Motiv, Tip, TipBug) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (id_finantare, denumire, data_text, data_versiune.year, cui_fisier, data_versiune, motiv, tip, fel))
            id_buget = cursor.lastrowid
        else:
            cursor.execute("UPDATE ORG_Buget SET DataVersiune = %s, Motiv = %s, Tip = %s, TipBug = %s WHERE IdOrgBuget = %s",
                           (data_versiune, motiv, tip, fel, id_buget))
        for venit, cheie, linie in chei:
            tabela, coloana = _tabela(venit)
            valori = [linie[n] for n in _TRIM]
            id_linie = plan.get((venit, cheie))
            if id_linie is None:
                coloane = ["IdOrgBuget", coloana] + list(_COLOANE_SUME)
                cursor.execute("INSERT INTO %s (%s) VALUES (%s)" % (tabela, ", ".join(coloane), ", ".join(["%s"] * len(coloane))),
                               [id_buget, cheie] + valori)
            else:
                cursor.execute("UPDATE %s SET %s WHERE IdLinie = %%s" % (tabela, ", ".join("%s = %%s" % c for c in _COLOANE_SUME)),
                               valori + [id_linie])
        conn.commit()
        logger.info("[forexe.finantare_buget_trim] %s: versiunea %s salvată (%d linii)", db_name, id_finantare, len(chei))
        return json_utf8({"salvat": True, "existent": False}, 200)
    except _Refuz as e:
        return json_utf8({"error": str(e)}, 400)
    except Exception as e:
        if conn is not None:
            try:
                conn.rollback()
            except Exception:
                logger.warning("[forexe.finantare_buget_trim] rollback esuat dupa eroarea de mai jos", exc_info=True)
        logger.error("[forexe.finantare_buget_trim] POST: %s", e, exc_info=True)
        return json_utf8({"error": "Bugetul nu a putut fi salvat."}, 500)
    finally:
        if conn is not None:
            conn.close()
