import json
import logging

from flask import g, request

from routes.auth.account_state import get_state
from routes.auth.ratelimit import LIMITER
from routes.portal.portal import _fail, _ip, _json, _user_units

from .session import deschide_sesiune
from .settings import origine_passkey
from .storage import amprenta, consuma_challenge, salveaza_challenge, tranzactie


logger = logging.getLogger(__name__)


def are_cheie_activa(p_cont, p_versiune):
    with tranzactie() as cursor:
        cursor.execute(
            "SELECT 1 FROM KBOT_MOBIL_PASSKEYS WHERE CONT = %s AND AUTH_VERSION = %s LIMIT 1",
            (p_cont, p_versiune),
        )
        return cursor.fetchone() is not None


def optiuni(v_tip):
    configuratie = origine_passkey()
    if not configuratie:
        return _fail("PASSKEY_INDISPONIBIL", "Cheile de acces nu sunt configurate pe server.", 503)
    if request.headers.get("Origin") != configuratie[0]:
        return _fail("ORIGINE_INVALIDA", "Deschideți aplicația de la adresa KBOT configurată.", 403)
    from webauthn import generate_authentication_options, generate_registration_options, options_to_json
    from webauthn.helpers.structs import (
        AuthenticatorSelectionCriteria, PublicKeyCredentialDescriptor, ResidentKeyRequirement,
        UserVerificationRequirement,
    )

    context = {"tip": v_tip}
    if v_tip == "inregistrare":
        if not g.mobil["prin_parola"]:
            return _fail("PAROLA_NECESARA", "Intrați cu parola KBOT pentru a adăuga o cheie de acces.", 403)
        cont = g.mobil["cont"]
        with tranzactie() as cursor:
            cursor.execute("SELECT CREDENTIAL_ID FROM KBOT_MOBIL_PASSKEYS WHERE CONT = %s AND AUTH_VERSION = %s",
                           (cont, g.mobil["versiune"]))
            existente = [PublicKeyCredentialDescriptor(id=bytes(rand[0])) for rand in cursor.fetchall()]
        options = generate_registration_options(
            rp_id=configuratie[1], rp_name="KBOT", user_id=amprenta(cont.encode()), user_name=cont,
            authenticator_selection=AuthenticatorSelectionCriteria(
                resident_key=ResidentKeyRequirement.REQUIRED, user_verification=UserVerificationRequirement.REQUIRED,
            ),
            exclude_credentials=existente,
        )
        context["sesiune"] = amprenta(g.mobil_token.encode()).hex()
    else:
        if LIMITER.is_blocked(_ip(), "kbot-mobil-passkey"):
            return _limitat()
        options = generate_authentication_options(
            rp_id=configuratie[1], user_verification=UserVerificationRequirement.REQUIRED,
        )
    cheie = json.loads(options_to_json(options))
    context["challenge"] = cheie["challenge"]
    identificator = salveaza_challenge(context)
    return _json({"cerere": identificator, "optiuni": cheie})


def verifica(v_tip, v_date):
    configuratie = origine_passkey()
    if not configuratie:
        return _fail("PASSKEY_INDISPONIBIL", "Cheile de acces nu sunt configurate pe server.", 503)
    if request.headers.get("Origin") != configuratie[0]:
        return _fail("ORIGINE_INVALIDA", "Deschideți aplicația de la adresa KBOT configurată.", 403)
    if v_tip == "intrare" and LIMITER.is_blocked(_ip(), "kbot-mobil-passkey"):
        return _limitat()
    if v_tip == "inregistrare" and not g.mobil["prin_parola"]:
        return _fail("PAROLA_NECESARA", "Intrați cu parola KBOT pentru a adăuga o cheie de acces.", 403)

    import webauthn
    from webauthn.helpers.exceptions import WebAuthnException

    sesiune = amprenta(g.mobil_token.encode()).hex() if v_tip == "inregistrare" else None
    context = consuma_challenge(v_date.get("cerere"), v_tip, sesiune)
    if not context:
        return _fail("CERERE_EXPIRATA", "Cererea a expirat. Încercați din nou.", 400)
    credential = v_date.get("credential")
    if not isinstance(credential, dict):
        return _refuz(v_tip)
    verificare = {
        "credential": credential,
        "expected_challenge": webauthn.base64url_to_bytes(context["challenge"]),
        "expected_rp_id": configuratie[1],
        "expected_origin": configuratie[0],
        "require_user_verification": True,
    }
    try:
        if v_tip == "inregistrare":
            rezultat = webauthn.verify_registration_response(**verificare)
            return _salveaza(rezultat)
        return _autentifica(credential, verificare)
    except (WebAuthnException, ValueError, TypeError) as eroare:
        logger.info("KbotMobil: răspuns WebAuthn refuzat (%s)", type(eroare).__name__)
        return _refuz(v_tip)


def _salveaza(v_rezultat):
    if len(v_rezultat.credential_id) > 1024:
        return _refuz("inregistrare")
    cheie = amprenta(v_rezultat.credential_id)
    cont, versiune = g.mobil["cont"], g.mobil["versiune"]
    with tranzactie() as cursor:
        cursor.execute("SELECT CONT, AUTH_VERSION FROM KBOT_MOBIL_PASSKEYS WHERE ID = %s FOR UPDATE", (cheie,))
        existent = cursor.fetchone()
        if existent:
            if existent == (cont, versiune):
                return _json({"ok": True})
            return _fail("CHEIE_EXISTENTA", "Această cheie există deja. Alegeți o cheie nouă.", 409)
        cursor.execute(
            "INSERT INTO KBOT_MOBIL_PASSKEYS (ID, CREDENTIAL_ID, PUBLIC_KEY, SIGN_COUNT, CONT, AUTH_VERSION) "
            "VALUES (%s, %s, %s, %s, %s, %s)",
            (cheie, v_rezultat.credential_id, v_rezultat.credential_public_key,
             v_rezultat.sign_count, cont, versiune),
        )
    return _json({"ok": True})


def _autentifica(v_credential, v_verificare):
    from webauthn import base64url_to_bytes, verify_authentication_response

    id_web = v_credential.get("rawId")
    if not isinstance(id_web, str) or len(id_web) > 1400:
        return _refuz("intrare")
    identificator = base64url_to_bytes(id_web)
    cheie = amprenta(identificator)
    with tranzactie() as cursor:
        cursor.execute(
            "SELECT CREDENTIAL_ID, PUBLIC_KEY, SIGN_COUNT, CONT, AUTH_VERSION "
            "FROM KBOT_MOBIL_PASSKEYS WHERE ID = %s FOR UPDATE", (cheie,),
        )
        rand = cursor.fetchone()
        if not rand or bytes(rand[0]) != identificator:
            return _refuz("intrare")
        _, publica, nr, cont, versiune = rand
        rezultat = verify_authentication_response(
            **v_verificare, credential_public_key=bytes(publica), credential_current_sign_count=nr,
        )
        if rezultat.credential_id != identificator:
            return _refuz("intrare")
        raspuns = v_credential.get("response") or {}
        user_handle = raspuns.get("userHandle")
        if not isinstance(user_handle, str) or base64url_to_bytes(user_handle) != amprenta(cont.encode()):
            return _refuz("intrare")
        trebuie_schimbata, versiune_curenta = get_state(cont)
        if trebuie_schimbata or versiune_curenta != versiune or not _user_units(cont):
            return _refuz("intrare")
        cursor.execute("UPDATE KBOT_MOBIL_PASSKEYS SET SIGN_COUNT = %s WHERE ID = %s",
                       (rezultat.new_sign_count, cheie))
    LIMITER.record_success(_ip(), "kbot-mobil-passkey")
    return deschide_sesiune(cont, versiune)


def _limitat():
    return _fail("RATE_LIMITED", "Prea multe încercări. Reîncercați peste 15 minute.", 429)


def _refuz(v_tip):
    if v_tip == "intrare":
        LIMITER.record_failure(_ip(), "kbot-mobil-passkey")
        return _fail("PASSKEY_REFUZAT", "Cheia de acces nu a putut fi folosită. Încercați cu parola KBOT.", 401)
    return _fail("PASSKEY_REFUZAT", "Cheia de acces nu a putut fi înregistrată.", 400)
