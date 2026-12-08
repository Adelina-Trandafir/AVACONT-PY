"""Autorul unei revizii KBOT, în aceeași tranzacție cu documentul."""

from routes.forexe.ddf_flux_core import _prezent
from utils.database import get_kbot_connection


def _are_autori(v_cursor, v_unitate):
    return _prezent(
        v_cursor, v_unitate, "kbot_mobil_ddf_autori",
        "SELECT COUNT(*) FROM information_schema.TABLES "
        "WHERE TABLE_SCHEMA = %s AND TABLE_NAME = 'KBOT_MOBIL_DDF_AUTORI'",
    )


def inregistreaza_autorul(v_cursor, v_sesiune, v_idrev):
    if _are_autori(v_cursor, v_sesiune.db_name):
        v_cursor.execute(
            "INSERT INTO KBOT_MOBIL_DDF_AUTORI (IDREV, CONT, ROL) VALUES (%s, %s, %s)",
            (v_idrev, v_sesiune.username, (v_sesiune.ctx or {}).get("Role") or None),
        )


def citeste_metadate(v_unitate, v_revizii):
    if not v_revizii:
        return {}
    rezultat = {}
    with get_kbot_connection(v_unitate) as conexiune, conexiune.cursor() as cursor:
        are_autori = _are_autori(cursor, v_unitate)
        are_data = _prezent(
            cursor, v_unitate, "kbot_mobil_data_adaugare",
            "SELECT COUNT(*) FROM information_schema.COLUMNS WHERE TABLE_SCHEMA = %s "
            "AND TABLE_NAME = 'FX_DDF_REV' AND COLUMN_NAME = 'DataAdugare'",
        )
        data = "r.DataAdugare" if are_data else "NULL"
        campuri_autor = "a.ROL, a.CONT, a.CREAT_LA" if are_autori else "NULL, NULL, NULL"
        legatura = "LEFT JOIN KBOT_MOBIL_DDF_AUTORI a ON a.IDREV = r.IDREV" if are_autori else ""
        for inceput in range(0, len(v_revizii), 250):
            lot = v_revizii[inceput:inceput + 250]
            parametri = ", ".join(["%s"] * len(lot))
            cursor.execute(
                f"SELECT r.IDREV, {data}, {campuri_autor} FROM FX_DDF_REV r {legatura} "
                f"WHERE r.IDREV IN ({parametri})", tuple(lot),
            )
            for idrev, data_inregistrarii, rol, k_email, data_crearii in cursor.fetchall():
                rezultat[idrev] = {
                    "creat_la": data_crearii.isoformat() + "Z" if data_crearii else None,
                    "inregistrat_la": data_inregistrarii.isoformat() if data_inregistrarii else None,
                    "rol_autor": rol,
                    "email_autor": k_email,
                }
    return rezultat
