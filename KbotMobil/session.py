import secrets
import time
from functools import wraps

from flask import g, request

from routes.auth.account_state import get_state
from routes.auth.session_store import STORE
from routes.portal.portal import PORTAL_MAX, PORTAL_TRUST, _NOTE_SESSION, _fail, _json, _user_units


ANTET = "X-Kbot-Mobil-Token"
NOTA = "kbot_mobil_session"


def deschide_sesiune(v_cont, v_versiune, v_prin_parola=False, *, p_confirmare_cod=None):
    token = secrets.token_urlsafe(32)
    identitate = {
        "cont": v_cont, "versiune": v_versiune, "prin_parola": v_prin_parola,
        "expira_la": time.time() + PORTAL_MAX,
    }
    STORE.put_note(token, NOTA, identitate, PORTAL_MAX)
    g.mobil = identitate
    raspuns = {"token": token, "expires_in": PORTAL_MAX}
    if p_confirmare_cod:
        raspuns.update(p_confirmare_cod)
    return _json(raspuns)


def cu_sesiune(v_actiune):
    @wraps(v_actiune)
    def ruleaza(*v_args, **v_kwargs):
        token = request.headers.get(ANTET, "")
        identitate = STORE.get_note(token, NOTA) if len(token) == 43 else None
        if identitate is None:
            return _fail("SESIUNE_EXPIRATA", "Sesiunea a expirat. Autentificați-vă din nou.", 401)
        trebuie_schimbata, versiune = get_state(identitate["cont"])
        if trebuie_schimbata or versiune != identitate["versiune"]:
            STORE.delete_note(token, NOTA)
            return _fail("SESIUNE_EXPIRATA", "Sesiunea a expirat. Autentificați-vă din nou.", 401)
        g.mobil = identitate
        g.mobil_token = token
        g.mobil_unitati = _user_units(identitate["cont"])
        if not g.mobil_unitati:
            return _fail("FARA_UNITATI", "Contul nu mai are nicio unitate asociată.", 403)
        return v_actiune(*v_args, **v_kwargs)
    return ruleaza


def preia_autentificare_portal(v_raspuns):
    if v_raspuns.status_code != 200:
        return v_raspuns
    date = v_raspuns.get_json()
    token = date.get("token")
    if not token:
        return v_raspuns
    nota = STORE.get_note(token, _NOTE_SESSION)
    STORE.delete_note(token, _NOTE_SESSION)
    if nota is None:
        return _fail("SESIUNE_EXPIRATA", "Sesiunea a expirat. Autentificați-vă din nou.", 401)
    trebuie_schimbata, versiune = get_state(nota["email"])
    if trebuie_schimbata:
        return _fail("PAROLA_DE_SCHIMBAT", "Schimbați parola contului în KBOT, apoi autentificați-vă din nou.", 403)
    trust = date.get("trust")
    confirmare_cod = {
        "trust": trust,
        "trust_expires_in": max(0, nota["issued_at"] + PORTAL_TRUST - time.time()),
    } if trust else None
    return deschide_sesiune(nota["email"], versiune, v_prin_parola=True, p_confirmare_cod=confirmare_cod)
