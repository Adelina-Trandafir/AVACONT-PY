"""The data a phone sends from «Trimite datele telefonului» (SLICE-MB01-12).

One entry per report in a log of its own, in the line format admin_logs.py reads,
so KBotAdmin shows it without opening the server.
"""

import json
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

from utils.clock import UtcFormatter


# admin_logs.py reads the same file name from the application root.
LOG_PATH = Path(__file__).resolve().parent.parent / "kbot_mobil_telefon.log"
LOG_BACKUPS = 3

# str.splitlines() also breaks on these, and json.dumps leaves them as they are.
_LINE_BREAKS = (" ", " ", "\x85")


def _jurnal():
    """A logger of its own, opened at the first report."""
    log = logging.getLogger("kbot_mobil_telefon")
    log.propagate = False
    if not log.handlers:
        handler = RotatingFileHandler(LOG_PATH, maxBytes=2 * 1024 * 1024, backupCount=LOG_BACKUPS,
                                      encoding="utf-8")
        handler.setFormatter(UtcFormatter("%(asctime)s - %(levelname)s - %(message)s"))
        log.addHandler(handler)
        log.setLevel(logging.INFO)
    return log


def _o_linie(v_text):
    for caracter in _LINE_BREAKS:
        v_text = v_text.replace(caracter, " ")
    return v_text


def _rezumat(v_telefon):
    """The few facts worth seeing in the list, before opening the entry."""
    aparat = v_telefon.get("device")
    aparat = aparat if isinstance(aparat, dict) else {}
    campuri = (
        ("model", aparat.get("model")),
        ("android", aparat.get("platformVersion")),
        ("display", v_telefon.get("display_mode")),
        ("permission", v_telefon.get("notification_permission")),
    )
    return " ".join(f"{nume}={json.dumps(valoare, ensure_ascii=False)[:60]}" for nume, valoare in campuri)


def scrie(v_cont, v_ip, v_telefon, v_server):
    detalii = json.dumps({"phone": v_telefon, "server": v_server}, ensure_ascii=False, indent=2)
    _jurnal().info("%s - {u=%s} phone report: %s", v_ip or "-", v_cont,
                   _o_linie(_rezumat(v_telefon)) + "\n" + _o_linie(detalii))
