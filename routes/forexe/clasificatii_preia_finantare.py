# routes/forexe/clasificatii_preia_finantare.py
"""
Slice AV25-06: takes into Clasificatii the values the window «Finantare.Org - diferente» showed (button «Preia»).

    POST /api/forexe/nomenclatoare/clasificatii/preia-finantare
        { "an": 2026,
          "randuri": [ { "id_clsf": n, "tip": "initial" | "rectificare", "data": "yyyy-mm-dd",
                         "document": "HCL nr.208/29.06.2026" (rectificare only), "trim1".."trim4": number } ] }
        -> 200 { "initiale": n, "rectificari_noi": n, "rectificari_actualizate": n }

Every row written here gets SursaValori = 2 (taken from finantare.org); a later change of its amounts by hand makes it 3
(clasificatii_edit.py). The whole request is written in one transaction: if one row cannot be written, nothing is.

  * initial   -> a budget VERSION of the classification starting on `data` (Clasificatii_Buget). A version that already starts on that
                 day is updated in place (its quarters are replaced); else a new row is added. Nothing is deleted.
  * rectificare -> a rectification with this document (Clasificatii_Rectificari). `trim1..4` are the INFLUENCES of the version (what
                 it changed), which is what a rectification row holds. A row that already carries this document is updated in
                 place; none = a new row dated `data`. Several rows with the same document are not guessed at: the request is refused.
"""
import logging
from datetime import date

import mysql.connector
from flask import g, request

from routes.auth.guard import require_session
from utils.database import get_kbot_connection

from . import forexe_bp
from .clasificatii_edit import (
    _MAX_DOCUMENT, _QUARTERS, _Refused, _amount, _classification, _json_utf8, _rollback, _text, _year,
)

logger = logging.getLogger(__name__)

_SQL_BUDGET_SAME_DAY = "SELECT IdBuget FROM Clasificatii_Buget WHERE IdClsf = %s AND An = %s AND DataInceput = %s"
_SQL_BUDGET_UPDATE = (
    "UPDATE Clasificatii_Buget SET Trim1 = %s, Trim2 = %s, Trim3 = %s, Trim4 = %s, SursaValori = 2 WHERE IdBuget = %s"
)
_SQL_BUDGET_INSERT = (
    "INSERT INTO Clasificatii_Buget (IdClsf, IdUnitate, An, DataInceput, Trim1, Trim2, Trim3, Trim4, SursaValori) "
    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 2)"
)
# The document is compared as the window compares it: runs of spaces collapsed, edges trimmed, case ignored (the collation).
_SQL_CORRECTION_SAME_DOCUMENT = (
    "SELECT ID FROM Clasificatii_Rectificari WHERE IdClsf = %s AND YEAR(Data) = %s "
    "AND REGEXP_REPLACE(TRIM(Document), '[[:space:]]+', ' ') = %s"
)
_SQL_CORRECTION_UPDATE = (
    "UPDATE Clasificatii_Rectificari SET Trim1 = %s, Trim2 = %s, Trim3 = %s, Trim4 = %s, SursaValori = 2 WHERE ID = %s"
)
_SQL_CORRECTION_INSERT = (
    "INSERT INTO Clasificatii_Rectificari "
    "(IdClsf, Capitol, Subcapitol, Articol, Alineat, Data, Document, Trim1, Trim2, Trim3, Trim4, SursaValori) "
    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 2)"
)


def _normalizeaza_document(text: str) -> str:
    return " ".join(text.split())


def _scrie_initial(cursor, clsf: dict, an: int, zi: date, sume: list, unde: str) -> None:
    cursor.execute(_SQL_BUDGET_SAME_DAY, (int(clsf["IDClsf"]), an, zi))
    existente = cursor.fetchall()
    if existente:
        cursor.execute(_SQL_BUDGET_UPDATE, (*sume, int(existente[0]["IdBuget"])))
    else:
        cursor.execute(_SQL_BUDGET_INSERT, (int(clsf["IDClsf"]), int(clsf["IdUnitate"]), an, zi, *sume))


def _scrie_rectificare(cursor, clsf: dict, an: int, zi: date, document: str, sume: list, unde: str) -> bool:
    """True when a new row was added, False when one was updated in place."""
    cursor.execute(_SQL_CORRECTION_SAME_DOCUMENT, (int(clsf["IDClsf"]), an, document))
    existente = cursor.fetchall()
    if len(existente) > 1:
        raise _Refused(f"{unde}: clasificația are {len(existente)} rectificări cu documentul «{document}»; nu se alege una la întâmplare. "
                       "Lăsați una singură, apoi reluați.")
    if existente:
        cursor.execute(_SQL_CORRECTION_UPDATE, (*sume, int(existente[0]["ID"])))
        return False
    cursor.execute(_SQL_CORRECTION_INSERT, (
        int(clsf["IDClsf"]), clsf["Capitol"], clsf["Subcapitol"], clsf["Articol"], clsf["Alineat"], zi, document, *sume))
    return True


@forexe_bp.route("/api/forexe/nomenclatoare/clasificatii/preia-finantare", methods=["POST"])
@require_session
def post_preia_finantare():
    """Writes the chosen rows of the window of differences into the budget / rectifications, all or nothing."""
    corp = request.get_json(silent=True)
    if not isinstance(corp, dict):
        return _json_utf8({"error": "Corp JSON lipsă sau nevalid."}, 400)
    db_name = g.session.db_name
    conn = None
    try:
        an = _year(corp.get("an"))
        randuri = corp.get("randuri")
        if not isinstance(randuri, list) or not randuri:
            raise _Refused("Nu a fost ales niciun rând de preluat.")
        conn = get_kbot_connection(db_name)
        conn.autocommit = False
        cursor = conn.cursor(dictionary=True, buffered=True)
        if not conn.in_transaction:
            conn.start_transaction()
        rezultat = {"initiale": 0, "rectificari_noi": 0, "rectificari_actualizate": 0}
        for pozitie, rand in enumerate(randuri, start=1):
            if not isinstance(rand, dict):
                raise _Refused(f"Rândul {pozitie} nu are forma așteptată.")
            unde = f"Rândul {pozitie}"
            try:
                id_clsf = int(rand.get("id_clsf"))
            except (TypeError, ValueError):
                raise _Refused(f"{unde}: lipsește clasificația.")
            try:
                zi = date.fromisoformat(_text(rand.get("data")))
            except ValueError:
                raise _Refused(f"{unde}: lipsește data sau nu este o dată.")
            if zi.year != an:
                raise _Refused(f"{unde}: data {zi:%d.%m.%Y} nu este în anul {an}.")
            sume = [_amount(rand, q, unde) for q in _QUARTERS]
            clsf = _classification(cursor, id_clsf)
            tip = _text(rand.get("tip"))
            if tip == "initial":
                _scrie_initial(cursor, clsf, an, zi, sume, unde)
                rezultat["initiale"] += 1
            elif tip == "rectificare":
                document = _normalizeaza_document(_text(rand.get("document")))
                if not document:
                    raise _Refused(f"{unde}: lipsește numărul documentului rectificării.")
                if len(document) > _MAX_DOCUMENT:
                    raise _Refused(f"{unde}: numărul documentului are peste {_MAX_DOCUMENT} caractere.")
                if _scrie_rectificare(cursor, clsf, an, zi, document, sume, unde):
                    rezultat["rectificari_noi"] += 1
                else:
                    rezultat["rectificari_actualizate"] += 1
            else:
                raise _Refused(f"{unde}: tipul «{tip}» nu este cunoscut.")
        conn.commit()
        logger.info("[forexe.clasificatii_preia_finantare] %s: %s", db_name, rezultat)
        return _json_utf8(rezultat, 200)
    except _Refused as e:
        _rollback(conn)
        return _json_utf8({"error": str(e)}, 400)
    except mysql.connector.IntegrityError as e:
        _rollback(conn)
        logger.error("[forexe.clasificatii_preia_finantare] %s: %s", db_name, e, exc_info=True)
        return _json_utf8({"error": f"Valorile nu s-au putut scrie (cheie duplicată): {e}"}, 409)
    except Exception as e:
        _rollback(conn)
        logger.error("[forexe.clasificatii_preia_finantare] %s: %s", db_name, e, exc_info=True)
        return _json_utf8({"error": f"Eroare la preluarea din Finantare.Org: {e}"}, 500)
    finally:
        if conn is not None:
            conn.close()
