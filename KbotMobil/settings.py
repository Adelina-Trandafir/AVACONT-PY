import os
import re
from importlib.util import find_spec
from pathlib import Path
from urllib.parse import urlsplit


def origine_passkey():
    origine = os.getenv("KBOT_MOBIL_ORIGIN", "").strip().rstrip("/")
    rezultat = urlsplit(origine)
    if (rezultat.scheme == "https" and rezultat.hostname and not rezultat.username
            and not rezultat.path and not rezultat.query and not rezultat.fragment
            and find_spec("webauthn") is not None):
        return origine, rezultat.hostname
    return None


def setari_push():
    public = os.getenv("KBOT_MOBIL_VAPID_PUBLIC", "").strip()
    privat = os.getenv("KBOT_MOBIL_VAPID_PRIVATE_FILE", "").strip()
    contact = os.getenv("KBOT_MOBIL_VAPID_CONTACT", "").strip()
    if (re.fullmatch(r"B[A-Za-z0-9_-]{86}", public) and privat and Path(privat).is_file()
            and contact.startswith("mailto:") and find_spec("pywebpush") is not None):
        return public, privat, contact
    return None
