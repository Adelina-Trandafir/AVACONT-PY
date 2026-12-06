import json
import secrets
from contextlib import contextmanager
from hashlib import sha256

from utils.database import get_kbot_connection


def amprenta(v_valoare):
    return sha256(v_valoare).digest()


@contextmanager
def tranzactie():
    with get_kbot_connection("AVACONT_COMUN") as conexiune, conexiune.cursor() as cursor:
        try:
            yield cursor
            conexiune.commit()
        except Exception:
            conexiune.rollback()
            raise


def salveaza_challenge(v_context):
    identificator = secrets.token_urlsafe(32)
    with tranzactie() as cursor:
        cursor.execute("DELETE FROM KBOT_MOBIL_CHALLENGES WHERE EXPIRA_LA <= UTC_TIMESTAMP()")
        cursor.execute(
            "INSERT INTO KBOT_MOBIL_CHALLENGES (ID, CONTEXT_JSON, EXPIRA_LA) "
            "VALUES (%s, %s, UTC_TIMESTAMP() + INTERVAL 3 MINUTE)",
            (amprenta(identificator.encode()), json.dumps(v_context)),
        )
    return identificator


def consuma_challenge(v_identificator, v_tip, v_sesiune=None):
    if not isinstance(v_identificator, str) or len(v_identificator) != 43:
        return None
    cheie = amprenta(v_identificator.encode())
    with tranzactie() as cursor:
        cursor.execute(
            "SELECT CONTEXT_JSON FROM KBOT_MOBIL_CHALLENGES "
            "WHERE ID = %s AND EXPIRA_LA > UTC_TIMESTAMP() FOR UPDATE", (cheie,),
        )
        rand = cursor.fetchone()
        if rand is None:
            return None
        context = json.loads(rand[0])
        if context["tip"] != v_tip or context.get("sesiune") != v_sesiune:
            return None
        cursor.execute("DELETE FROM KBOT_MOBIL_CHALLENGES WHERE ID = %s", (cheie,))
        return context
