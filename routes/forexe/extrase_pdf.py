# routes/forexe/extrase_pdf.py
"""
The original PDF of a bank statement (slice EXT0-01), kept as FOREXE sent it.

    GET /api/forexe/extrase/pdf/<idexf>   -> the bytes of the statement's PDF
    PUT /api/forexe/extrase/pdf/<idexf>   -> stores them (raw body, X-Sha256 / X-Sha-Precedent)

The transport, the checksum checks and the "no silent overwrite" rule are the ones of pdf.py;
this file only describes the family and says clearly when the table is not there yet
(sql/EXT0_01_fx_extrase_pdf.sql). The client uploads only the statements the import has just
written.
"""
import logging

from flask import g

from routes.auth.guard import require_session
from utils.database import get_kbot_connection

from . import forexe_bp
from .pdf import _descarca, _incarca, _json_utf8

logger = logging.getLogger(__name__)

TABLE = "FX_Extrase_PDF"

# "bucati": False -- every statement is a different file, so there is nothing to share between
# rows; the whole file is stored.
SPEC = {
    "tabela": TABLE,
    "cheie": "IDEXF",
    "parinte": "FX_Extrase_F",
    "eticheta": "extras",
    "roluri": (),
    "bucati": False,
}

_MISSING_TABLE = ("Tabela pentru PDF-urile extraselor nu există în această bază "
                  "(sql/EXT0_01_fx_extrase_pdf.sql nu a fost rulat).")


def has_pdf_table(cursor) -> bool:
    """Is the table of this slice on the connected database?"""
    cursor.execute(
        "SELECT COUNT(*) FROM information_schema.TABLES "
        " WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s", (TABLE,))
    row = cursor.fetchone()
    return bool(row) and int(row[0]) == 1


def _file_name(cursor, idexf: int):
    """The name FOREXE gave the file, from the statement row itself."""
    cursor.execute(
        "SELECT NumeFisier FROM FX_Extrase_F WHERE IDEXF = %s LIMIT 1", (idexf,))
    row = cursor.fetchone()
    return row[0] if row else None


def _missing_table_answer():
    """None when the table is there, otherwise the answer that names the SQL file."""
    conn = None
    try:
        conn = get_kbot_connection(g.session.db_name)
        if has_pdf_table(conn.cursor()):
            return None
        return _json_utf8({"error": _MISSING_TABLE}, 409)
    except Exception as e:
        logger.error(f"[forexe.extrase.pdf] {e}", exc_info=True)
        return _json_utf8({"error": f"Eroare la citirea PDF-ului extrasului: {e}"}, 500)
    finally:
        if conn is not None:
            conn.close()


@forexe_bp.route("/api/forexe/extrase/pdf/<int:idexf>", methods=["GET"])
@require_session
def get_extras_pdf(idexf):
    """The PDF of one statement (raw bytes)."""
    return _missing_table_answer() or _descarca(SPEC, idexf)


@forexe_bp.route("/api/forexe/extrase/pdf/<int:idexf>", methods=["PUT"])
@require_session
def put_extras_pdf(idexf):
    """Stores the PDF of one statement."""
    return _missing_table_answer() or _incarca(SPEC, idexf, _file_name)
