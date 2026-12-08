"""Abonamente Web Push și situația listelor la ultima livrare."""

import base64
import json
import re
import secrets
from urllib.parse import urlsplit

from mysql.connector import DatabaseError

from .documents import DOC_DDF
from .storage import amprenta, tranzactie


_PREFIX_GOOGLE = {"fcm.googleapis.com", "android.googleapis.com"}
_BAZA64 = re.compile(r"[A-Za-z0-9_-]+={0,2}\Z")


def valida_endpoint(v_endpoint):
    if not isinstance(v_endpoint, str) or not 1 <= len(v_endpoint) <= 2048:
        raise ValueError("Adresă Web Push invalidă.")
    if any(ord(c) < 33 or ord(c) > 126 or c == "\\" for c in v_endpoint):
        raise ValueError("Adresă Web Push invalidă.")
    url = urlsplit(v_endpoint)
    gazda = url.hostname or ""
    acceptata = gazda in _PREFIX_GOOGLE or gazda == "updates.push.services.mozilla.com"
    acceptata = acceptata or gazda.endswith(".push.apple.com")
    if (url.scheme != "https" or url.netloc != gazda or not url.path.startswith("/")
            or url.path == "/" or url.query or url.fragment or not acceptata):
        raise ValueError("Serviciul de notificări al acestui browser nu este acceptat.")
    return v_endpoint


def _cheie(v_text, v_lungime):
    if not isinstance(v_text, str) or len(v_text) > 90 or not _BAZA64.fullmatch(v_text):
        raise ValueError("Cheile abonamentului Web Push sunt invalide.")
    brut = base64.urlsafe_b64decode(v_text.rstrip("=") + "=" * (-len(v_text.rstrip("=")) % 4))
    if len(brut) != v_lungime:
        raise ValueError("Cheile abonamentului Web Push sunt invalide.")
    return brut


def valideaza_abonament(v_date):
    if not isinstance(v_date, dict) or not isinstance(v_date.get("keys"), dict):
        raise ValueError("Abonamentul Web Push lipsește.")
    endpoint = valida_endpoint(v_date.get("endpoint"))
    p256dh = _cheie(v_date["keys"].get("p256dh"), 65)
    auth = _cheie(v_date["keys"].get("auth"), 16)
    from cryptography.hazmat.primitives.asymmetric.ec import EllipticCurvePublicKey, SECP256R1

    EllipticCurvePublicKey.from_encoded_point(SECP256R1(), p256dh)
    return {"endpoint": endpoint, "keys": {
        "p256dh": base64.urlsafe_b64encode(p256dh).decode().rstrip("="),
        "auth": base64.urlsafe_b64encode(auth).decode().rstrip("="),
    }}


def stare_atribuiri(v_documente):
    rezultat = {}
    for rand in v_documente:
        k_parts = [rand["idrev"], rand["rol_destinatar"], rand["semnaturi"]]
        # DDF keeps its old form, so the state already stored does not announce those again.
        if rand["tip"] != DOC_DDF:
            k_parts.insert(0, rand["tip"])
        identitate = json.dumps(k_parts, separators=(",", ":"))
        rezultat.setdefault(rand["db_name"], []).append(identitate)
    return {db: sorted(randuri) for db, randuri in rezultat.items()}


def salveaza_abonament(v_cont, v_versiune, v_abonament, v_stare):
    cheie = amprenta(v_abonament["endpoint"].encode())
    with tranzactie() as cursor:
        # Conexiunea păstrează lacătul până după commit sau rollback.
        cursor.execute("SELECT GET_LOCK('kbot_mobil_push_activare', 10)")
        if cursor.fetchone()[0] != 1:
            raise DatabaseError("Nu s-a putut obține lacătul pentru activarea notificărilor KBOT Mobil.")

        cursor.execute("SELECT CONT, AUTH_VERSION, SUBSCRIPTION_JSON FROM KBOT_MOBIL_PUSH WHERE ID = %s FOR UPDATE",
                       (cheie,))
        existent = cursor.fetchone()
        acelasi_abonament = False
        if existent:
            vechi = json.loads(existent[2])
            if not secrets.compare_digest(vechi["keys"]["auth"], v_abonament["keys"]["auth"]):
                raise ValueError("Abonamentul s-a schimbat. Dezactivați notificările și activați-le din nou.")
            acelasi_abonament = existent[:2] == (v_cont, v_versiune) and vechi == v_abonament
        if not acelasi_abonament:
            cursor.execute(
                "INSERT INTO KBOT_MOBIL_PUSH (ID, CONT, AUTH_VERSION, SUBSCRIPTION_JSON, STARE_JSON, GENERATIE) "
                "VALUES (%s, %s, %s, %s, %s, %s) ON DUPLICATE KEY UPDATE "
                "CONT = VALUES(CONT), AUTH_VERSION = VALUES(AUTH_VERSION), SUBSCRIPTION_JSON = VALUES(SUBSCRIPTION_JSON), "
                "STARE_JSON = VALUES(STARE_JSON), GENERATIE = VALUES(GENERATIE), REINCEARCA_LA = NULL, ESUARI = 0",
                (cheie, v_cont, v_versiune, json.dumps(v_abonament), json.dumps(v_stare), secrets.token_bytes(16)),
            )
        cursor.execute(
            "DELETE FROM KBOT_MOBIL_PUSH WHERE CONT = %s AND ID <> %s", (v_cont, cheie),
        )


def exista_abonament(v_cont, v_versiune, v_endpoint):
    with tranzactie() as cursor:
        cursor.execute("SELECT 1 FROM KBOT_MOBIL_PUSH WHERE ID = %s AND CONT = %s AND AUTH_VERSION = %s",
                       (amprenta(v_endpoint.encode()), v_cont, v_versiune))
        return cursor.fetchone() is not None


def sterge_abonament(v_cont, v_endpoint):
    with tranzactie() as cursor:
        cursor.execute("DELETE FROM KBOT_MOBIL_PUSH WHERE ID = %s AND CONT = %s",
                       (amprenta(v_endpoint.encode()), v_cont))
