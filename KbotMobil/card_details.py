"""What a card of KBOT Mobil shows besides the document: commitment names and CAB note authors."""

from routes.forexe.ddf_flux_core import _prezent
from utils.database import COMMON_DB, get_kbot_connection


_BATCH = 250


def read_commitment_names(v_db, v_codes):
    """CodAngajament -> the name the operator gave (Alias), else the FOREXE description."""
    k_codes = sorted({k_code for k_code in v_codes if k_code})
    if not k_codes:
        return {}
    k_names = {}
    with get_kbot_connection(v_db) as k_connection, k_connection.cursor() as k_cursor:
        k_has_alias = _prezent(
            k_cursor, v_db, "kbot_mobil_alias",
            "SELECT COUNT(*) FROM information_schema.COLUMNS WHERE TABLE_SCHEMA = %s "
            "AND TABLE_NAME = 'FX_Angajamente' AND COLUMN_NAME = 'Alias'",
        )
        k_column = "COALESCE(NULLIF(TRIM(Alias), ''), Descriere)" if k_has_alias else "Descriere"
        for k_start in range(0, len(k_codes), _BATCH):
            k_batch = k_codes[k_start:k_start + _BATCH]
            k_marks = ", ".join(["%s"] * len(k_batch))
            k_cursor.execute(
                f"SELECT CodAngajament, {k_column} FROM FX_Angajamente "
                f"WHERE CodAngajament IN ({k_marks})", tuple(k_batch),
            )
            k_names.update(k_cursor.fetchall())
    return k_names


def read_note_authors(v_db, v_note_ids):
    """IDNC -> the e-mail that saved the note and the role that account has in the unit now."""
    if not v_note_ids:
        return {}
    k_authors = {}
    with get_kbot_connection(v_db) as k_connection, k_connection.cursor() as k_cursor:
        for k_start in range(0, len(v_note_ids), _BATCH):
            k_batch = v_note_ids[k_start:k_start + _BATCH]
            k_marks = ", ".join(["%s"] * len(k_batch))
            k_cursor.execute(
                f"SELECT n.IDNC, n.UN, u.Rol FROM FX_NoteCAB n "
                f"LEFT JOIN {COMMON_DB}.Unitati_Utilizatori u ON u.UN = n.UN AND u.DC = %s "
                f"WHERE n.IDNC IN ({k_marks})", (v_db, *k_batch),
            )
            for k_id, k_email, k_role in k_cursor.fetchall():
                k_authors[k_id] = {"email_autor": k_email, "rol_autor": k_role}
    return k_authors
