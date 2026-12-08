import logging
import time
from pathlib import Path

import mysql.connector
from flask import Blueprint, g, request, send_from_directory
from werkzeug.exceptions import BadRequest

from routes.auth.session_store import STORE
from routes.portal.portal import _fail, _json, portal_login, portal_verifica

from . import diagnostic, passkeys, push
from .documents import citeste_lista
from .session import NOTA, cu_sesiune, preia_autentificare_portal
from .settings import origine_passkey, setari_push


logger = logging.getLogger(__name__)
mobile_bp = Blueprint("kbot_mobil", __name__)
_WEB = Path(__file__).with_name("web")
_FISIERE = {
    "app.js", "diagnostic.js", "passkey.js", "push-client.js", "service-worker.js", "manifest.webmanifest",
    "app.css", "layout.css", "documents.css", "icon-192.png",
}


@mobile_bp.get("/kbot-mobil/")
def pagina():
    raspuns = send_from_directory(_WEB, "index.html")
    raspuns.headers["Content-Security-Policy"] = (
        "default-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
    )
    raspuns.headers["Referrer-Policy"] = "no-referrer"
    return raspuns


@mobile_bp.get("/kbot-mobil/<string:v_fisier>")
def resursa(v_fisier):
    if v_fisier not in _FISIERE:
        return _fail("RESURSA_INEXISTENTA", "Resursa nu există.", 404)
    if v_fisier == "manifest.webmanifest":
        return send_from_directory(_WEB, "manifest.json", mimetype="application/manifest+json")
    return send_from_directory(_WEB, v_fisier)


@mobile_bp.after_request
def antete(v_raspuns):
    v_raspuns.headers["Cache-Control"] = "no-store"
    v_raspuns.headers["X-Content-Type-Options"] = "nosniff"
    return v_raspuns


@mobile_bp.errorhandler(mysql.connector.Error)
def eroare_db(v_eroare):
    logger.error("KbotMobil: operațiunea %s a eșuat în MariaDB (cod %s)", request.endpoint, v_eroare.errno)
    return _fail("DB_ERROR", "Datele KBOT nu au putut fi accesate. Încercați din nou.", 503)


@mobile_bp.errorhandler(BadRequest)
def cerere_invalida(v_eroare):
    logger.info("KbotMobil: corpul cererii este invalid pentru %s (HTTP %s)", request.endpoint, v_eroare.code)
    return _fail("CERERE_INVALIDA", "Cererea nu conține datele așteptate.", 400)


def _date(v_limita=16384):
    if not request.is_json or request.content_length is None or request.content_length > v_limita:
        raise BadRequest()
    date = request.get_json()
    if not isinstance(date, dict):
        raise BadRequest()
    return date


@mobile_bp.get("/api/kbot-mobil/optiuni")
def optiuni():
    configuratie_push = setari_push()
    return _json({
        "passkey": origine_passkey() is not None,
        "push_public": configuratie_push[0] if configuratie_push else None,
    })


@mobile_bp.post("/api/kbot-mobil/parola")
def parola():
    _date(2048)
    return preia_autentificare_portal(portal_login())


@mobile_bp.post("/api/kbot-mobil/cod")
def cod_email():
    _date(2048)
    return preia_autentificare_portal(portal_verifica())


@mobile_bp.post("/api/kbot-mobil/passkey/intrare/optiuni")
def optiuni_intrare():
    return passkeys.optiuni("intrare")


@mobile_bp.post("/api/kbot-mobil/passkey/intrare/verifica")
def verifica_intrare():
    return passkeys.verifica("intrare", _date())


@mobile_bp.post("/api/kbot-mobil/passkey/inregistrare/optiuni")
@cu_sesiune
def optiuni_inregistrare():
    return passkeys.optiuni("inregistrare")


@mobile_bp.post("/api/kbot-mobil/passkey/inregistrare/verifica")
@cu_sesiune
def verifica_inregistrare():
    return passkeys.verifica("inregistrare", _date())


@mobile_bp.get("/api/kbot-mobil/documente")
@cu_sesiune
def documente():
    randuri, necitite = citeste_lista(g.mobil_unitati, v_cu_metadate=True)
    are_cheie_activa = not g.mobil["prin_parola"] or (
        origine_passkey() is not None and passkeys.are_cheie_activa(g.mobil["cont"], g.mobil["versiune"])
    )
    return _json({
        "cont": g.mobil["cont"],
        "expira_in": max(0, g.mobil["expira_la"] - time.time()),
        "poate_inregistra_cheie": g.mobil["prin_parola"],
        "are_cheie_activa": are_cheie_activa,
        # The card names the unit only for an account that has more than one.
        "mai_multe_unitati": len({k_unit["DC"] for k_unit in g.mobil_unitati}) > 1,
        "documente": [{
            "tip": rand["tip"], "unitate": rand["unitate"], "obiect": rand["obiect"], "cod": rand["cod"],
            "revizie": rand["revizie"], "data_document": rand["data_document"],
            "creat_la": rand.get("creat_la"), "inregistrat_la": rand.get("inregistrat_la"),
            "nume_angajament": rand.get("nume_angajament"),
            "rol_autor": rand.get("rol_autor"), "email_autor": rand.get("email_autor"),
        } for rand in randuri],
        "unitati_necitite": list(necitite.values()),
    })


@mobile_bp.post("/api/kbot-mobil/push/stare")
@cu_sesiune
def stare_notificari():
    endpoint = _endpoint_optional(_date(4096))
    activ = endpoint and push.exista_abonament(g.mobil["cont"], g.mobil["versiune"], endpoint)
    return _json({"activ": bool(activ)})


@mobile_bp.post("/api/kbot-mobil/push/activeaza")
@cu_sesiune
def activeaza_notificari():
    if not setari_push():
        return _fail("PUSH_INDISPONIBIL", "Notificările nu sunt configurate pe server.", 503)
    date = _date(4096)
    try:
        abonament = push.valideaza_abonament(date)
        randuri, necitite = citeste_lista(g.mobil_unitati)
        if necitite:
            return _fail("LISTA_INCOMPLETA", "Lista nu a putut fi citită complet. Încercați din nou să activați notificările.", 503)
        push.salveaza_abonament(g.mobil["cont"], g.mobil["versiune"], abonament, push.stare_atribuiri(randuri))
    except ValueError as eroare:
        logger.info("KbotMobil: abonamentul Web Push a fost refuzat (%s)", type(eroare).__name__)
        return _fail("ABONAMENT_INVALID", str(eroare), 400)
    return _json({"activ": True})


@mobile_bp.post("/api/kbot-mobil/push/dezactiveaza")
@cu_sesiune
def dezactiveaza_notificari():
    endpoint = _endpoint_optional(_date(4096))
    if endpoint:
        push.sterge_abonament(g.mobil["cont"], endpoint)
    return _json({"activ": False})


@mobile_bp.post("/api/kbot-mobil/diagnostic")
@cu_sesiune
def diagnostic_telefon():
    date = _date(32768)
    diagnostic.scrie(g.mobil["cont"], request.remote_addr, date, {
        "user_agent": request.headers.get("User-Agent", ""),
        "push_configured": bool(setari_push()),
    })
    return _json({"ok": True})


@mobile_bp.post("/api/kbot-mobil/iesire")
@cu_sesiune
def iesire():
    endpoint = _endpoint_optional(_date(4096))
    if endpoint:
        push.sterge_abonament(g.mobil["cont"], endpoint)
    STORE.delete_note(g.mobil_token, NOTA)
    return _json({"ok": True})


def _endpoint_optional(v_date):
    endpoint = v_date.get("endpoint")
    if endpoint is None:
        return None
    try:
        return push.valida_endpoint(endpoint)
    except ValueError as eroare:
        raise BadRequest() from eroare
