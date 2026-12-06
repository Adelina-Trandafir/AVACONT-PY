"""O trecere a livrării Web Push, lansată periodic pe server."""

import json
import logging
from datetime import datetime, timedelta, timezone

import mysql.connector

from routes.auth.account_state import get_state
from routes.portal.portal import _user_units

from .documents import citeste_lista
from .push import stare_atribuiri, valida_endpoint
from .settings import setari_push
from .storage import amprenta, tranzactie
from utils.database import get_kbot_connection


logger = logging.getLogger(__name__)


def _trimite(v_abonament, v_id_mesaj, v_setari):
    from pywebpush import WebPushException, webpush
    from requests import RequestException, Session

    class SesiuneFaraRedirect(Session):
        def send(v_sesiune, v_cerere, **v_optiuni):
            valida_endpoint(v_cerere.url)
            v_optiuni["allow_redirects"] = False
            return super().send(v_cerere, **v_optiuni)

    try:
        valida_endpoint(v_abonament["endpoint"])
        with SesiuneFaraRedirect() as sesiune:
            raspuns = webpush(
                subscription_info=v_abonament, data=json.dumps({"tag": v_id_mesaj}),
                vapid_private_key=v_setari[1], vapid_claims={"sub": v_setari[2]},
                headers={"Topic": v_id_mesaj}, ttl=300, timeout=8, requests_session=sesiune,
            )
        return "trimis", raspuns.status_code
    except WebPushException as eroare:
        cod = eroare.response.status_code if eroare.response is not None else None
        if cod in (404, 410):
            return "expirat", cod
        return "eroare", cod or type(eroare).__name__
    except (RequestException, ValueError, OSError) as eroare:
        return "eroare", type(eroare).__name__


def _livreaza(v_id, v_generatie, v_curent, v_necitite, v_setari):
    with tranzactie() as cursor:
        cursor.execute(
            "SELECT SUBSCRIPTION_JSON, STARE_JSON, ESUARI FROM KBOT_MOBIL_PUSH "
            "WHERE ID = %s AND GENERATIE = %s FOR UPDATE", (v_id, v_generatie),
        )
        rand = cursor.fetchone()
        if not rand:
            return True
        abonament, stare, esuari = rand
        anterior = json.loads(stare)
        curent = {**v_curent, **{db: anterior[db] for db in v_necitite if db in anterior}}
        for db in v_necitite.keys() - anterior.keys():
            curent.pop(db, None)
        atribuiri_noi = {
            db: sorted(set(atribuiri) - set(anterior.get(db, [])))
            for db, atribuiri in curent.items() if db not in v_necitite
        }
        atribuiri_noi = {db: item for db, item in atribuiri_noi.items() if item}
        if atribuiri_noi:
            date = json.dumps(atribuiri_noi, sort_keys=True).encode()
            id_mesaj = amprenta(v_generatie + date).hex()[:32]
            rezultat, cod = _trimite(json.loads(abonament), id_mesaj, v_setari)
            if rezultat == "expirat":
                logger.info("KbotMobil push: abonament expirat (%s)", cod)
                cursor.execute("DELETE FROM KBOT_MOBIL_PUSH WHERE ID = %s", (v_id,))
                return True
            if rezultat == "eroare":
                logger.error("KbotMobil push: livrare eșuată pentru abonamentul %s (%s)", v_id.hex()[:12], cod)
                pauza = min(60, 2 ** min(esuari, 6))
                urmatoarea = datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(minutes=pauza)
                cursor.execute("UPDATE KBOT_MOBIL_PUSH SET REINCEARCA_LA = %s, ESUARI = ESUARI + 1 WHERE ID = %s",
                               (urmatoarea, v_id))
                return False
        if curent != anterior or esuari:
            cursor.execute(
                "UPDATE KBOT_MOBIL_PUSH SET STARE_JSON = %s, REINCEARCA_LA = NULL, ESUARI = 0 WHERE ID = %s",
                (json.dumps(curent), v_id),
            )
    return not v_necitite


def _stare_cont(v_cont, v_cache_unitati):
    trebuie_schimbata, versiune = get_state(v_cont)
    unitati = _user_units(v_cont)
    if trebuie_schimbata or not unitati:
        return None, {}, {}
    documente, necitite = citeste_lista(unitati, v_cache=v_cache_unitati)
    return versiune, stare_atribuiri(documente), necitite


def executa():
    configuratie = setari_push()
    if not configuratie:
        logger.error("KbotMobil push: dependențele sau cheile VAPID lipsesc.")
        return 1
    succes = True
    with get_kbot_connection("AVACONT_COMUN") as conexiune, conexiune.cursor() as cursor:
        cursor.execute("SELECT GET_LOCK('kbot_mobil_push_worker', 0)")
        lacat = cursor.fetchone()[0]
        if lacat is None:
            logger.error("KbotMobil push: MariaDB nu a putut obține lacătul de livrare.")
            return 1
        if lacat == 0:
            logger.info("KbotMobil push: o altă trecere este deja în curs.")
            return 0
        cursor.execute(
            "SELECT ID, CONT, AUTH_VERSION, GENERATIE FROM KBOT_MOBIL_PUSH "
            "WHERE REINCEARCA_LA IS NULL OR REINCEARCA_LA <= UTC_TIMESTAMP() ORDER BY CONT"
        )
        abonamente = cursor.fetchall()
        conexiune.commit()  # Lacătul este al conexiunii și se eliberează la închiderea ei.
        cache_unitati = {}
        cache_cont = {}
        for identificator, cont, versiune, generatie in abonamente:
            try:
                if cont not in cache_cont:
                    cache_cont[cont] = _stare_cont(cont, cache_unitati)
                versiune_curenta, curent, necitite = cache_cont[cont]
                if versiune_curenta == versiune:
                    succes = _livreaza(identificator, generatie, curent, necitite, configuratie) and succes
                else:
                    with tranzactie() as modificare:
                        modificare.execute("DELETE FROM KBOT_MOBIL_PUSH WHERE ID = %s AND GENERATIE = %s",
                                            (identificator, generatie))
            except mysql.connector.Error:
                succes = False
                logger.exception("KbotMobil push: starea abonamentului %s nu a putut fi procesată",
                                 identificator.hex()[:12])
    return 0 if succes else 1


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    raise SystemExit(executa())
