# routes/forexe/ddf_flux_core.py
"""
The rules of the DDF signing flow for DDFs created in K-BOT (slice 0124-03). No routes here: this module
is imported by `routes/auth/guard.py` (the restricted roles), by `pdf.py` (who may read / write a revision's
PDF, and where `DeSemnat` moves on) and by `ddf_flux.py` (the routes of the flow).

`FX_DDF_REV.DeSemnat` (sql/0124) = the ROLE that has to sign the revision next. NULL = the revision is not in
the flow (every revision that existed before the column, every DDF that comes from FOREXE).

    generated (section A only)  -> DeSemnat = the role of the document's compartment (FX_DDF_COMP_ROL)
    A signed                    -> 'Contabil'   (the accountant or the FOREXE proxy signs B)
    B signed                    -> 'Director'
    Ordonator signed            -> NULL

THE CRITICAL RULE (operator, 30.10.2026): a `Secretar` or an `Administrator` must not see any DDF other than the ones
addressed to their role. EVERYTHING ELSE they could do before stays as it was (operator, same day: «in rest au voie sa faca
ce aveau voie»). It is enforced on the server, in two places:
  * `refuza_restrans` -- called by the guard for those roles on the DDF routes (`/api/forexe/ddf*`) and the angajament dump: a route
    that names a revision is allowed only if the revision is addressed to the role; a DDF route nobody listed stays closed;
    routes outside the DDF area are not touched;
  * `filtreaza_ddf` -- `GET /api/forexe/ddf` (all revisions of an angajament) answers with the addressed revisions only.
"""
import json
import logging
import re

import mysql.connector
from flask import current_app, g, request
from mysql.connector import errorcode

from utils.database import get_kbot_connection

logger = logging.getLogger(__name__)

ROL_ADMINISTRATOR = "Administrator"
ROL_SECRETAR = "Secretar"
ROL_IMPUTERNICIT = "Imputernicit"
ROL_CONTABIL = "Contabil"
ROL_DIRECTOR = "Director"

# The roles an operator may give a compartment (who signs section A for it).
ROLURI_FLUX = (ROL_ADMINISTRATOR, ROL_SECRETAR, ROL_IMPUTERNICIT, ROL_CONTABIL, ROL_DIRECTOR)

# See the module note: these roles reach the allow-list below and nothing else.
ROLURI_RESTRANSE = frozenset({ROL_SECRETAR, ROL_ADMINISTRATOR})

# What a signature moves DeSemnat to.
DUPA_A = ROL_CONTABIL
DUPA_B = ROL_DIRECTOR

_ROLURI_SEMNATURA = ("A", "B", "Ordonator")

# The routes a restricted role may call. Everything else answers 403.
_PREFIXE_AUTH = ("/api/auth/",)
_RUTA_LISTA = "/api/forexe/ddf/de-semnat"
_RUTA_PDF = re.compile(r"^/api/forexe/ddf/pdf/\d+$")


def rol_sesiune() -> str:
    """The role of the unit the session is logged into (`ctx["Role"]`, set at login)."""
    s = getattr(g, "session", None)
    return str(((getattr(s, "ctx", None) or {}).get("Role")) or "")


def roluri_vizibile(rol: str) -> tuple:
    """The `DeSemnat` values a role finds addressed to it. A proxy also sees what is the accountant's."""
    if rol == ROL_IMPUTERNICIT:
        return (ROL_IMPUTERNICIT, ROL_CONTABIL)
    if rol in (ROL_ADMINISTRATOR, ROL_SECRETAR, ROL_CONTABIL, ROL_DIRECTOR):
        return (rol,)
    return ()


def json_utf8(payload, status):
    body = json.dumps(payload, ensure_ascii=False, default=str)
    return current_app.response_class(body, status=status, mimetype="application/json")


# ---------------------------------------------------------------------------------------
# Columns / tables that may not exist yet on a unit database (sql/0124 not carried there)
# ---------------------------------------------------------------------------------------
_PREZENTA = {}

_SQL_ARE_COLOANA = (
    "SELECT COUNT(*) FROM information_schema.COLUMNS "
    " WHERE TABLE_SCHEMA = %s AND TABLE_NAME = 'FX_DDF_REV' AND COLUMN_NAME = 'DeSemnat'"
)
_SQL_ARE_TABELA = (
    "SELECT COUNT(*) FROM information_schema.TABLES "
    " WHERE TABLE_SCHEMA = %s AND TABLE_NAME = 'FX_DDF_COMP_ROL'"
)


def _prezent(cursor, db_name: str, cheie: str, sql: str) -> bool:
    """Probed once per database; only a True answer is remembered (a database where the script is run later
    starts working without a restart)."""
    if _PREZENTA.get((db_name, cheie)):
        return True
    cursor.execute(sql, (db_name,))
    row = cursor.fetchone()
    value = next(iter(row.values())) if isinstance(row, dict) else (row[0] if row else 0)
    present = bool(value)
    if present:
        _PREZENTA[(db_name, cheie)] = True
    return present


def are_de_semnat(cursor, db_name: str) -> bool:
    return _prezent(cursor, db_name, "desemnat", _SQL_ARE_COLOANA)


def are_comp_rol(cursor, db_name: str) -> bool:
    return _prezent(cursor, db_name, "comprol", _SQL_ARE_TABELA)


# ---------------------------------------------------------------------------------------
# DeSemnat is set when a K-BOT-made revision is CREATED (called by ddf_edit.py's save)
# ---------------------------------------------------------------------------------------
def rol_pentru_revizie_noua(cursor, db_name: str, comp: str):
    """The role that signs section A of a revision being created, by the document's compartment.

    Returns (False, None) when the unit has no flow (sql/0124 not carried there): the revision is made the old way, outside the flow.
    Returns (True, role) otherwise; role is None when the compartment has no role -- the caller refuses the save with a message.
    Works with a tuple cursor and a dictionary cursor alike.
    """
    if not are_de_semnat(cursor, db_name) or not are_comp_rol(cursor, db_name):
        return False, None
    cursor.execute("SELECT Rol FROM FX_DDF_COMP_ROL WHERE Comp = %s", ((comp or "").strip(),))
    row = cursor.fetchone()
    if not row:
        return True, None
    rol = next(iter(row.values())) if isinstance(row, dict) else row[0]
    return True, (rol or None)


# ---------------------------------------------------------------------------------------
# DeSemnat moves with every signature (called by pdf.py inside the upload's transaction)
# ---------------------------------------------------------------------------------------
def urmatorul(semnatura: str, curent):
    """Who signs next, given the roles now in the PDF and the current `DeSemnat`."""
    roluri = {r.strip() for r in (semnatura or "").split(",") if r.strip()}
    if "Ordonator" in roluri:
        return None
    if "B" in roluri:
        return DUPA_B
    if "A" in roluri:
        return DUPA_A
    return curent


def avanseaza(cursor, db_name: str, idrev: int, semnatura: str) -> None:
    """Moves `DeSemnat` of a revision that is in the flow. A revision outside the flow (NULL), or a database
    without the column, is left alone. Runs in the caller's transaction (no commit here)."""
    if not are_de_semnat(cursor, db_name):
        return
    cursor.execute("SELECT DeSemnat FROM FX_DDF_REV WHERE IDREV = %s", (idrev,))
    row = cursor.fetchone()
    if not row or row[0] is None:
        return
    nou = urmatorul(semnatura, row[0])
    if nou != row[0]:
        cursor.execute("UPDATE FX_DDF_REV SET DeSemnat = %s WHERE IDREV = %s", (nou, idrev))
        logger.info("[forexe.ddf_flux] %s: IDREV=%s DeSemnat %s -> %s (semnatura=%s)",
                    db_name, idrev, row[0], nou, semnatura)


# ---------------------------------------------------------------------------------------
# What a restricted role may see of the DDFs (called by routes/auth/guard.py, and by ddf.py)
# ---------------------------------------------------------------------------------------
_RX_PDF = re.compile(r"^/api/forexe/ddf/pdf/(\d+)(?:/print)?$")
_RX_DRAFT = re.compile(r"^/api/forexe/ddf/draft/\d+/(\d+)$")
_RX_REV = re.compile(r"^/api/forexe/ddf/rev/(\d+)$")
_RX_TRIMITERE = re.compile(r"^/api/forexe/ddf/trimitere/(\d+)(?:/.*)?$")
_RX_ATT = re.compile(r"^/api/forexe/ddf/att/(\d+)/imagine$")
_RUTA_DUMP = "/api/forexe/angajament/dump"
_RUTA_DDF = "/api/forexe/ddf"
_RUTA_LISTA = "/api/forexe/ddf/de-semnat"
# Lookup lists of the DDF editor: they show no document, so they stay open to everybody.
_CITIRI_LIBERE = frozenset({
    "/api/forexe/ddf/clasificatii", "/api/forexe/ddf/parteneri",
    "/api/forexe/ddf/comp", "/api/forexe/ddf/surse-program",
    "/api/forexe/ddf/tipuri-angajament",
})


def _interzis():
    return json_utf8({"error": "Cu acest rol se văd doar documentele de fundamentare care vă sunt adresate.",
                      "reason": "ROL_RESTRANS"}, 403)


def _idrev_al_atasamentului(cursor, id_rev_att: int):
    cursor.execute("SELECT IDREV FROM FX_DDF_REV_ATT WHERE IdRevAtt = %s", (id_rev_att,))
    row = cursor.fetchone()
    return row[0] if row else None


def _revizie_adresata(idrev, rol: str, id_rev_att=None) -> bool:
    """Is the revision (or the one the attachment belongs to) addressed to the role? Fails closed on any error."""
    db_name = g.session.db_name
    conn = None
    try:
        conn = get_kbot_connection(db_name)
        cursor = conn.cursor()
        if id_rev_att is not None:
            idrev = _idrev_al_atasamentului(cursor, id_rev_att)
        if idrev is None or not are_de_semnat(cursor, db_name):
            return False
        cursor.execute("SELECT DeSemnat FROM FX_DDF_REV WHERE IDREV = %s", (idrev,))
        row = cursor.fetchone()
        return bool(row and row[0] in roluri_vizibile(rol))
    except Exception as e:
        logger.error("[forexe.ddf_flux] verificarea accesului la revizie: %s", e, exc_info=True)
        return False
    finally:
        if conn is not None:
            conn.close()


def refuza_restrans(path: str, method: str):
    """None = go on. A response = stop with it. Only a Secretar / Administrator is ever refused here.

    Inside the DDF area a route that names a revision is allowed for the revisions addressed to the role; an upload of a PDF
    must carry exactly the signature `A` (they sign section A and nothing else). A DDF route not listed here is closed.
    """
    rol = rol_sesiune()
    if rol not in ROLURI_RESTRANSE:
        return None
    if path == _RUTA_DUMP:
        return _interzis()
    if not (path == _RUTA_DDF or path.startswith(_RUTA_DDF + "/")):
        return None                                   # outside the DDF area: as it always was
    if path == _RUTA_LISTA or (path == _RUTA_DDF and method == "GET"):
        return None                                   # the list of what is addressed; the DDF read is filtered in ddf.py
    if method == "GET" and path in _CITIRI_LIBERE:
        return None

    m = _RX_PDF.match(path)
    if m:
        if method == "PUT":
            roluri = [r.strip() for r in (request.headers.get("X-Semnatura") or "").split(",") if r.strip()]
            if roluri != ["A"]:
                return json_utf8({"error": "Cu acest rol se semnează doar Secțiunea A."}, 403)
        return None if _revizie_adresata(int(m.group(1)), rol) else json_utf8(
            {"error": "Documentul nu există sau nu vă este adresat."}, 404)
    for rx in (_RX_DRAFT, _RX_REV, _RX_TRIMITERE):
        m = rx.match(path)
        if m:
            return None if _revizie_adresata(int(m.group(1)), rol) else _interzis()
    m = _RX_ATT.match(path)
    if m:
        return None if _revizie_adresata(None, rol, id_rev_att=int(m.group(1))) else _interzis()
    return _interzis()


# ---------------------------------------------------------------------------------------
# DIR1-05: the director sees a DDF / ORD only from the moment it waits for the «Ordonator»
# signature (and afterwards, once signed). Nothing that has not reached the director yet.
# ---------------------------------------------------------------------------------------
STARE_PDF_FINAL = 3   # FX_DDF_REV.StareTrimitere (ddf_stare.STAGE_FINAL_PDF)


def _semnate(semnatura) -> set:
    return {r.strip() for r in (semnatura or "").split(",") if r.strip()}


def ddf_a_ajuns_la_director(revizie: dict) -> bool:
    """Signed by the ordonator already, addressed to the director by the flow, or (revisions outside the
    flow) A and B signed, PDF on the server and past the send -- the rule of ddf_director.py."""
    semnate = _semnate(revizie.get("semnatura"))
    if "Ordonator" in semnate or revizie.get("de_semnat") == ROL_DIRECTOR:
        return True
    trimisa = (revizie.get("stare_trimitere") == STARE_PDF_FINAL
               or bool(revizie.get("incarcat")) or bool(revizie.get("preluat")))
    return {"A", "B"} <= semnate and bool(revizie.get("pdf_sha256")) and trimisa


# ORD0-01 (operator, 08.12.2026): the signature order of an ordonantare, which is also its minimum:
# 1 specialist department, 2 the person with CAB / Forexebug access, 3 own preventive financial
# control, then the credit orderer (form field 5). FX_ORD.Semnatura keeps fields 1-2 as one mark
# («AB») and 3-4 as another («CD»), so each field is read from the signature log.
ORD_FIELDS_BEFORE_APPROVAL = (1, 2, 3)


def ord_fields_signed_sql(k_alias: str) -> str:
    """SQL conditions: the signatures before the approval are logged for `<k_alias>.IDORDP`."""
    return "".join(
        " AND EXISTS (SELECT 1 FROM FX_PDF_SEMNATURI s "
        f"             WHERE s.IDORDP = {k_alias}.IDORDP "
        f"               AND s.Camp REGEXP 'SignatureField{k_field}([^0-9]|$)') "
        for k_field in ORD_FIELDS_BEFORE_APPROVAL)


def _ords_with_fields_signed(k_db_name: str, k_ids: list) -> set:
    """The keys among `k_ids` that carry the signatures before the approval. None without the log."""
    if not k_ids:
        return set()
    k_connection = None
    try:
        k_connection = get_kbot_connection(k_db_name)
        k_cursor = k_connection.cursor()
        k_marks = ", ".join(["%s"] * len(k_ids))
        k_cursor.execute(
            f"SELECT o.IDORDP FROM FX_ORD o WHERE o.IDORDP IN ({k_marks})" + ord_fields_signed_sql("o"),
            tuple(k_ids))
        return {k_row[0] for k_row in k_cursor.fetchall()}
    except mysql.connector.Error as k_error:
        if k_error.errno != errorcode.ER_NO_SUCH_TABLE:
            logger.error("[forexe.ddf_flux] %s: ordonantare signatures could not be read: %s",
                         k_db_name, k_error)
            raise
        logger.info("[forexe.ddf_flux] %s: no signature log: %s", k_db_name, k_error)
        return set()
    finally:
        if k_connection is not None:
            k_connection.close()


def ord_a_ajuns_la_director(ordonantare: dict, k_fields_signed: bool) -> bool:
    """Signed by the ordonator already, or waiting for that signature: the earlier ones logged and
    marked on a PDF stored on the server."""
    semnate = _semnate(ordonantare.get("semnatura"))
    if "Ordonator" in semnate:
        return True
    return k_fields_signed and {"AB", "CD"} <= semnate and bool(ordonantare.get("pdf_sha256"))


def filtreaza_ord(ordonantari: list, linii: list):
    """The ORD read of a director keeps only what has reached them; everybody else gets it whole."""
    if rol_sesiune() != ROL_DIRECTOR:
        return ordonantari, linii
    k_signed = _ords_with_fields_signed(g.session.db_name, [o["idordp"] for o in ordonantari])
    ramase = {o["idordp"] for o in ordonantari if ord_a_ajuns_la_director(o, o["idordp"] in k_signed)}
    return ([o for o in ordonantari if o["idordp"] in ramase],
            [x for x in linii if x.get("idordp") in ramase])


def filtreaza_ddf(revizii: list, linii: list, sectiuneb: list, atasamente: list):
    """For a restricted role the DDF read keeps only the addressed revisions (and their rows), for a director only
    the revisions that have reached them (DIR1-05); everybody else gets it whole. Returns the four lists."""
    rol = rol_sesiune()
    if rol == ROL_DIRECTOR:
        ramase = {r["idrev"] for r in revizii if ddf_a_ajuns_la_director(r)}
    elif rol in ROLURI_RESTRANSE:
        vizibile = roluri_vizibile(rol)
        ramase = {r["idrev"] for r in revizii if r.get("de_semnat") in vizibile}
    else:
        return revizii, linii, sectiuneb, atasamente
    return ([r for r in revizii if r["idrev"] in ramase],
            [x for x in linii if x.get("idrev") in ramase],
            [x for x in sectiuneb if x.get("idrev") in ramase],
            [x for x in atasamente if x.get("idrev") in ramase])
