"""
Treasury IBAN of the payer of an order of payment (slice ME01-56 / AV02-14; port of the Access functions CreeazaIBAN and CreeazaConturiIBAN, mdl_Functii_Generale).

The account is made from the budget classification: 'RO00TREZ' + SursaCont of the unit (e.g. 24A) + the first two characters of the chapter + subchapter and article
without dots + alineat, padded with 'X' to 24 characters; then the two check digits (ISO 13616: the BBAN and the country code go through mod 97).
"""

LUNGIME_IBAN_RO = 24


def creeaza_iban(iban: str) -> str:
    """The IBAN with its check digits computed: the characters 3-4 are replaced (Access CreeazaIBAN). Empty in, empty out."""
    if not iban:
        return ""
    if len(iban) < 5:
        raise ValueError("IBAN prea scurt: %r" % iban)
    # the standard rearrangement: everything after the check digits, then the country code and 00; letters become 10..35 (A=10 ... Z=35)
    mutat = iban[4:] + iban[:2] + "00"
    rest = int("".join(str(int(ch, 36)) for ch in mutat.upper())) % 97
    return iban[:2] + ("%02d" % (98 - rest)) + iban[4:]


def iban_trezorerie(sursa_cont: str, capitol: str, subcapitol: str, articol: str, alineat: str) -> str:
    """The treasury IBAN of a classification, or '' when the unit has no treasury code (SursaCont). Access: CreeazaConturiIBAN."""
    sursa_cont = (sursa_cont or "").strip().upper()
    if not sursa_cont:
        return ""
    baza = "RO00TREZ" + sursa_cont + (capitol or "")[:2] + (subcapitol or "").replace(".", "") + (articol or "").replace(".", "") + (alineat or "")
    if len(baza) > LUNGIME_IBAN_RO:
        raise ValueError("Codul de trezorerie și clasificația dau un IBAN mai lung de %d caractere: %s" % (LUNGIME_IBAN_RO, baza))
    return creeaza_iban(baza + "X" * (LUNGIME_IBAN_RO - len(baza)))
