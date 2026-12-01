"""Received e-Factura invoices for FISCOLINO: the server calls ANAF with the unit's token (SLICE-FS02-04).

The PC never calls ANAF here and never sees a token: it asks for the list, then for one zip at a time. A download
carries the ticket the list gave for that message, so a company can only download what ANAF listed for its CIF
(one ANAF token may be allowed to read several companies).
"""

import hashlib
import hmac
import re

from . import anaf_api, fiscolino_tokens as tokens
from .tokens import EfEroare

DAYS = 60                                   # ANAF's widest window
RECEIVED = "FACTURA PRIMITA"
_TICKET = re.compile(r"[0-9a-f]{64}")


def _ticket(p_key, p_cif, p_id):
    text = f"fiscolino-primite|{p_cif}|{p_id}"
    return hmac.new(p_key.encode("ascii"), text.encode("ascii"), hashlib.sha256).hexdigest()


def messages(p_conn, p_cur, p_cif):
    """The received invoices ANAF lists for the last `DAYS` days."""
    cfg = tokens.config()
    token = tokens.access_token(p_conn, p_cur, p_cif)
    found = []
    for item in anaf_api.lista_mesaje(token, p_cif, DAYS):
        message_id = item.get("id", "")
        if item.get("tip", "").upper() != RECEIVED or not anaf_api.is_id(message_id):
            continue
        found.append({"id": message_id, "id_solicitare": item.get("id_solicitare", ""),
                      "bilet": _ticket(cfg.token_key, p_cif, message_id)})
    return {"cui": p_cif, "mesaje": found}


def download(p_conn, p_cur, p_cif, p_id, p_ticket):
    """The zip ANAF keeps for a message that `messages` listed for this CIF."""
    cfg = tokens.config()
    if not anaf_api.is_id(p_id) or not _TICKET.fullmatch(p_ticket) \
            or not hmac.compare_digest(_ticket(cfg.token_key, p_cif, p_id), p_ticket):
        raise EfEroare("Mesajul cerut nu este în lista firmei. Preluați din nou facturile.", "MESAJ_INTERZIS", 403)
    return anaf_api.descarca(tokens.access_token(p_conn, p_cur, p_cif), p_id)
