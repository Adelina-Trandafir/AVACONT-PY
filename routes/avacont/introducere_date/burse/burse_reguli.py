# routes/avacont/introducere_date/burse/burse_reguli.py
"""
Rules of the scholarships (slice AV20-06; plan docs/PLANS/PLAN_AV_BURSE.md §5.1 and §5.4): the fingerprint of a row, the cleaning and the check of the IBAN and the CNP.
No Flask and no database here.

The fingerprint is the SAME text as `AvcBurseFingerprint` of AVC.Migrator (a row brought from Access must be recognised when the file is imported again):
    SHA-256, lower-case hex, of  CNP | CHILD | IBAN | AMOUNT | EXPLANATION
    CNP, IBAN: no whitespace at all, upper case.   CHILD, EXPLANATION: no diacritics (Unicode decomposition, the combining marks dropped), upper case,
    every run of whitespace is one space.   AMOUNT: two decimals, a point.
The name of the holder, the sequence number, the sheet and the class are NOT in it.

The database checks nothing (rule of the operator, 02.12.2026); these checks run only when a row is ADDED from K-BOT.
"""
import hashlib
import unicodedata
from decimal import Decimal, InvalidOperation

from utils import partner_accounts, persoane

CENT = Decimal("0.01")
LIMITA_SUMA = Decimal("10000000000000000")


def _upper(text):
    """Upper case letter by letter, a letter that would become two (ß) stays: the invariant upper case of .NET."""
    return "".join(c.upper() if len(c.upper()) == 1 else c for c in text)


def _compact(value):
    return _upper("".join(str(value or "").split()))


def _words(value):
    decomposed = unicodedata.normalize("NFD", str(value or ""))
    plain = "".join(c for c in decomposed if unicodedata.category(c) != "Mn")
    return _upper(" ".join(unicodedata.normalize("NFC", plain).split()))


def amprenta(cnp, copil, iban, suma, explicatie):
    """The fingerprint of a row (see the top of the file). `suma` is a Decimal."""
    text = "|".join((_compact(cnp), _words(copil), _compact(iban), format(suma.quantize(CENT), "f"), _words(explicatie)))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def nume_normal(value):
    """A name for comparison: the text the fingerprint uses, with hyphens as spaces."""
    return _words(str(value or "").replace("-", " "))


def curata_iban(value):
    """The IBAN as it is saved: trimmed, no space inside (some write a space after RO), upper case."""
    return _compact(value)


def curata_cnp(value):
    return "".join(str(value or "").split())


def motiv_iban(iban):
    """'' when the (cleaned) IBAN may be added, else why not. Minimum asked by the operator: the length; a Romanian IBAN has 24 characters."""
    if not iban:
        return "IBAN lipsă."
    if not partner_accounts.is_iban(iban):
        return "IBAN-ul nu are forma unui IBAN (două litere, două cifre, apoi litere sau cifre)."
    if iban.startswith("RO") and len(iban) != 24:
        return "Un IBAN românesc are 24 de caractere; acesta are %d." % len(iban)
    return ""


def motiv_cnp(cnp):
    """'' when the (cleaned) CNP is valid (the rule of vercnp, utils/persoane.cnp_of), else why not."""
    if not cnp:
        return "CNP lipsă."
    if not persoane.cnp_of(cnp):
        return "CNP-ul nu este valid."
    return ""


def suma_din(value):
    """The amount as a Decimal with two decimals, or None when it is not a number the table can hold."""
    try:
        suma = Decimal(str(value).strip().replace(",", ".")) if value is not None and str(value).strip() != "" else None
    except (InvalidOperation, ValueError):
        return None
    if suma is None or not suma.is_finite() or abs(suma) >= LIMITA_SUMA:
        return None
    cu_doua_zecimale = suma.quantize(CENT)
    if cu_doua_zecimale != suma:   # a third decimal is refused, never rounded away
        return None
    return cu_doua_zecimale
