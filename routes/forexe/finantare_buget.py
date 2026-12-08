# routes/forexe/finantare_buget.py
"""
The history of the budget versions downloaded from finantare.org (slice ORG0-02), tables of sql/ORG0_02.

    GET  /api/forexe/finantare/bugete    {"cui_unitate", "bugete": [ {id_finantare, denumire, data_text, an, ..., "linii": [...]} ]}
    POST /api/forexe/finantare/bugete    one version: {"id_finantare", "denumire", "data_text", "antet": {...}, "linii": [...]}
                                         -> {"salvat": true} or {"salvat": false, "existent": true}

A version is saved only into the unit it belongs to: the file's cui_ip must be the unit's own fiscal code
(utils.partner_accounts.unit_cui), else 409 ALTA_UNITATE; a unit without a code accepts nothing.

A version is written once, whole, in one transaction, and never rewritten. Every line links to the nomenclator ONLY by key:
  - an expense line to Clasificatii.IDClsf, found by SS (sector + source), ClsfF (functional) and ClsfE (economic), among
    the units of that sector+source and of the year of the file;
  - a revenue line (economic code 00.00.00) to Clasificatii_Venituri.IdClsfV, found by SS, Capitol, SubCapitol, Paragraf.
Each key must match exactly ONE row. A line with none or several refuses the whole version (409), naming every such line:
nothing is guessed, added to the nomenclator or saved without its link.

Amounts travel as text («20000.00») or null, so no money value passes through a float.
"""
import logging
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

_SUME = (("cb_an_0", "CbAn0"), ("cb_an_1", "CbAn1"), ("cb_an_2", "CbAn2"), ("cb_an_3", "CbAn3"),
         ("cb_an_ult", "CbAnUlt"), ("ca_an_0", "CaAn0"), ("limita_ca_an_0", "LimitaCaAn0"))

# Header attributes of the file: wire name, column, longest value the column holds.
_ANTET = (("luna_r", "LunaR", 10), ("tip_bug", "TipBug", 10), ("an_apr", "AnApr", 10), ("d_rec", "DRec", 10),
          ("suma_control", "SumaControl", 50), ("nume_ip", "NumeIp", 255), ("cui_ip", "CuiIp", 30),
          ("special", "Special", 10), ("ord_tert", "OrdTert", 10))

_CODURI = ("cod_sec_bug", "cod_sfin", "cf_cap", "cf_scap", "cf_par", "ce_titlu", "ce_art", "ce_alin")

_SQL_CLSF = (
    "SELECT IDClsf FROM Clasificatii WHERE SS = %s AND ClsfF = %s AND ClsfE = %s AND IdUnitate IN "
    "(SELECT IdUnitate FROM " + UNITS_SQL + " U WHERE SursaSector = %s AND An = %s AND Ascuns = 0 AND Proiect = 0)"
)
_SQL_CLSF_VENIT = (
    "SELECT IdClsfV FROM Clasificatii_Venituri WHERE SS = %s AND Capitol = %s AND SubCapitol = %s AND Paragraf = %s"
)


class _Refuz(ValueError):
    """A request the server will not write; the text is for the operator."""


def _are_tabele(cursor, db_name):
    cursor.execute(
        "SELECT COUNT(*) FROM information_schema.TABLES WHERE TABLE_SCHEMA = %s "
        "AND TABLE_NAME IN ('ORG_Buget', 'ORG_BugetCheltuiala', 'ORG_BugetVenit')",
        (db_name,))
    return cursor.fetchall()[0][0] == 3


def _fara_tabele():
    return json_utf8({"error": "Tabelele istoricului de bugete nu există pe această unitate "
                               "(scriptul ORG0_02 nu a ajuns pe baza unității)."}, 409)


def _refuza_alta_unitate(conn, db_name, antet):
    """The 409 answer when the file is not this unit's budget (or that cannot be checked); None when it is."""
    cui_unitate = unit_cui(conn.cursor(dictionary=True), db_name)
    if not cui_unitate:
        return json_utf8({"error": "Unitatea nu are cod fiscal în datele ei, deci nu se poate verifica al cui este bugetul.",
                          "reason": "ALTA_UNITATE"}, 409)
    cui_fisier = normalize_cui(antet.get("cui_ip"))
    if cui_fisier != cui_unitate:
        return json_utf8({"error": "Bugetul este al altei unități și nu s-a salvat: în fișier CUI %s (%s), iar unitatea "
                                   "în care sunteți are CUI %s."
                                   % (cui_fisier or "lipsă", str(antet.get("nume_ip") or "").strip(), cui_unitate),
                          "reason": "ALTA_UNITATE"}, 409)
    return None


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


def _citeste_linie(brut, pozitie):
    if not isinstance(brut, dict):
        raise _Refuz("Linia %d din fișier nu poate fi citită." % pozitie)
    linie = {}
    for nume in _CODURI:
        linie[nume] = _text(brut.get(nume), 10, nume)
        if not linie[nume]:
            raise _Refuz("Linia %d din fișier nu are «%s»." % (pozitie, nume))
    linie["cod_prog_bug"] = _text(brut.get("cod_prog_bug"), 20, "cod_prog_bug")
    linie["sect"] = _text(brut.get("sect"), 5, "sect")
    for nume, _coloana in _SUME:
        linie[nume] = _suma(brut.get(nume), nume)
    return linie


def _cheie_linie(cursor, linie, an):
    """(is_revenue, key) of one line, or (is_revenue, None, why) when it has no single classification."""
    ss = linie["cod_sec_bug"] + linie["cod_sfin"]
    venit = linie["ce_titlu"] == "00" and linie["ce_art"] == "00" and linie["ce_alin"] == "00"
    functional = "%s.%s.%s" % (linie["cf_cap"], linie["cf_scap"], linie["cf_par"])
    if venit:
        cursor.execute(_SQL_CLSF_VENIT, (ss, linie["cf_cap"], linie["cf_scap"], linie["cf_par"]))
        eticheta = "%s venit %s" % (ss, functional)
        nomenclator = "Clasificații venituri"
    else:
        cursor.execute(_SQL_CLSF, (ss, linie["cf_cap"] + linie["cf_scap"] + linie["cf_par"],
                                   linie["ce_titlu"] + linie["ce_art"] + linie["ce_alin"], ss, an))
        eticheta = "%s %s / %s.%s.%s" % (ss, functional, linie["ce_titlu"], linie["ce_art"], linie["ce_alin"])
        nomenclator = "Clasificații (anul %d)" % an
    randuri = cursor.fetchall()
    if len(randuri) == 1:
        return venit, int(randuri[0][0]), None
    if not randuri:
        return venit, None, "%s: nu există în %s" % (eticheta, nomenclator)
    return venit, None, "%s: se potrivește cu %d rânduri din %s" % (eticheta, len(randuri), nomenclator)


def _insereaza(cursor, tabela, coloana_cheie, randuri):
    if not randuri:
        return
    coloane = ["IdOrgBuget", coloana_cheie, "CodProgBug", "Sect"] + [c for _n, c in _SUME]
    sql = "INSERT INTO %s (%s) VALUES (%s)" % (tabela, ", ".join(coloane), ", ".join(["%s"] * len(coloane)))
    cursor.executemany(sql, randuri)


def _citeste_linii(cursor, tabela, sql_nomenclator, bugete):
    """Appends the lines of one table to their versions."""
    coloane = ", ".join("L.%s" % c for _n, c in _SUME)
    cursor.execute("SELECT L.IdOrgBuget, L.CodProgBug, L.Sect, %s, %s ORDER BY L.IdOrgBuget, L.IdLinie"
                   % (coloane, sql_nomenclator % tabela))
    for rand in cursor.fetchall():
        buget = bugete.get(rand["IdOrgBuget"])
        if buget is None:
            continue
        linie = {"venit": tabela == "ORG_BugetVenit", "ss": rand["SS"], "cod_functional": rand["CodFunctional"],
                 "cod_economic": rand["CodEconomic"], "denumire": rand["Denumire"] or "",
                 "cod_prog_bug": rand["CodProgBug"], "sect": rand["Sect"]}
        for nume, coloana in _SUME:
            linie[nume] = None if rand[coloana] is None else str(rand[coloana])
        buget["linii"].append(linie)


# The two halves after the amounts: the nomenclator columns and the join that brings them, each through its key only.
_SQL_NOMENCLATOR_CHELTUIALA = (
    "C.SS AS SS, CONCAT(LEFT(C.Capitol, 2), '.', C.Subcapitol) AS CodFunctional, "
    "CONCAT(C.Articol, '.', C.Alineat) AS CodEconomic, C.Denumire AS Denumire "
    "FROM %s L INNER JOIN Clasificatii C ON C.IDClsf = L.IdClsf"
)
_SQL_NOMENCLATOR_VENIT = (
    "V.SS AS SS, CONCAT_WS('.', V.Capitol, V.SubCapitol, V.Paragraf) AS CodFunctional, "
    "'' AS CodEconomic, V.Denumire AS Denumire "
    "FROM %s L INNER JOIN Clasificatii_Venituri V ON V.IdClsfV = L.IdClsfV"
)


@forexe_bp.route("/api/forexe/finantare/bugete", methods=["GET"])
@require_session
def get_finantare_bugete():
    """Every saved version with its lines, the newest number of finantare.org first."""
    refuz = _refuza_rol()
    if refuz is not None:
        return refuz
    db_name = g.session.db_name
    conn = None
    try:
        conn = get_kbot_connection(db_name)
        if not _are_tabele(conn.cursor(), db_name):
            return _fara_tabele()
        cursor = conn.cursor(dictionary=True)
        cursor.execute("SELECT IdOrgBuget, IdBugetFinantare, Denumire, DataText, An, %s FROM ORG_Buget "
                       "ORDER BY IdBugetFinantare DESC" % ", ".join(c for _n, c, _l in _ANTET))
        bugete = {}
        for rand in cursor.fetchall():
            buget = {"id_finantare": int(rand["IdBugetFinantare"]), "denumire": rand["Denumire"],
                     "data_text": rand["DataText"], "an": int(rand["An"]), "linii": []}
            for nume, coloana, _limita in _ANTET:
                buget[nume] = rand[coloana]
            bugete[rand["IdOrgBuget"]] = buget
        _citeste_linii(cursor, "ORG_BugetCheltuiala", _SQL_NOMENCLATOR_CHELTUIALA, bugete)
        _citeste_linii(cursor, "ORG_BugetVenit", _SQL_NOMENCLATOR_VENIT, bugete)
        return json_utf8({"cui_unitate": unit_cui(cursor, db_name), "bugete": list(bugete.values())}, 200)
    except Exception as e:
        logger.error("[forexe.finantare_buget] GET: %s", e, exc_info=True)
        return json_utf8({"error": "Istoricul bugetelor nu a putut fi citit."}, 500)
    finally:
        if conn is not None:
            conn.close()


@forexe_bp.route("/api/forexe/finantare/bugete", methods=["POST"])
@require_session
def post_finantare_buget():
    """Saves ONE version, whole or not at all. A version already saved is left as it is."""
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
        if not denumire or not data_text:
            raise _Refuz("Versiunea nu are denumire sau dată.")
        antet = corp.get("antet") or {}
        an = _intreg(antet.get("an"), "an")
        valori_antet = [_text(antet.get(nume), limita, nume) for nume, _coloana, limita in _ANTET]
        brute = corp.get("linii")
        if not isinstance(brute, list) or not brute:
            raise _Refuz("Fișierul versiunii nu are nicio linie de buget.")
        linii = [_citeste_linie(brut, i) for i, brut in enumerate(brute, start=1)]

        conn = get_kbot_connection(db_name)
        cursor = conn.cursor()
        if not _are_tabele(cursor, db_name):
            return _fara_tabele()
        refuz = _refuza_alta_unitate(conn, db_name, antet)
        if refuz is not None:
            return refuz
        cursor.execute("SELECT COUNT(*) FROM ORG_Buget WHERE IdBugetFinantare = %s", (id_finantare,))
        if cursor.fetchall()[0][0] > 0:
            return json_utf8({"salvat": False, "existent": True}, 200)

        # Every key is found before anything is written, so the refusal names all the lines at once.
        chei = []
        probleme = []
        for linie in linii:
            venit, cheie, de_ce = _cheie_linie(cursor, linie, an)
            if cheie is None:
                probleme.append(de_ce)
            else:
                chei.append((venit, cheie, linie))
        if probleme:
            return json_utf8({"error": "Versiunea nu a fost salvată, linii fără o singură clasificație:\n"
                                       + "\n".join(sorted(set(probleme))),
                              "reason": "CLASIFICATIE_LIPSA"}, 409)

        coloane = ["IdBugetFinantare", "Denumire", "DataText", "An"] + [c for _n, c, _l in _ANTET]
        cursor.execute("INSERT INTO ORG_Buget (%s) VALUES (%s)" % (", ".join(coloane), ", ".join(["%s"] * len(coloane))),
                       [id_finantare, denumire, data_text, an] + valori_antet)
        id_buget = cursor.lastrowid
        cheltuieli = []
        venituri = []
        for venit, cheie, linie in chei:
            rand = [id_buget, cheie, linie["cod_prog_bug"], linie["sect"]] + [linie[n] for n, _c in _SUME]
            (venituri if venit else cheltuieli).append(rand)
        _insereaza(cursor, "ORG_BugetCheltuiala", "IdClsf", cheltuieli)
        _insereaza(cursor, "ORG_BugetVenit", "IdClsfV", venituri)
        conn.commit()
        logger.info("[forexe.finantare_buget] %s: bugetul %s salvat (%d cheltuieli, %d venituri)",
                    db_name, id_finantare, len(cheltuieli), len(venituri))
        return json_utf8({"salvat": True, "existent": False}, 200)
    except _Refuz as e:
        return json_utf8({"error": str(e)}, 400)
    except Exception as e:
        if conn is not None:
            try:
                conn.rollback()
            except Exception:
                logger.warning("[forexe.finantare_buget] rollback esuat dupa eroarea de mai jos", exc_info=True)
        logger.error("[forexe.finantare_buget] POST: %s", e, exc_info=True)
        return json_utf8({"error": "Bugetul nu a putut fi salvat."}, 500)
    finally:
        if conn is not None:
            conn.close()
