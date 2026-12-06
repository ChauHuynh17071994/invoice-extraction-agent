"""Finnish (and SEPA) invoice identifiers: check digits and normalisation.

- **Y-tunnus** (business id): 7 digits + mod-11 check digit, printed ``1234567-8``.
  The EU VAT id is ``FI`` + the same 8 digits without the hyphen.
- **Viitenumero** (national payment reference): 3-19 digits, the last one a
  7-3-1 weighted check digit, printed in groups of five.
- **RF reference** (ISO 11649 creditor reference): ``RF`` + 2 check digits + up
  to 21 alphanumerics, mod-97 like an IBAN. Finnish banks accept it for any
  viitenumero: ``RFxx`` + the national reference.
- **IBAN**: country code + 2 check digits + BBAN, mod-97 == 1, with the
  per-country length checked for the countries in ``IBAN_LENGTHS``.

All validators accept the printed forms (spaces, hyphens, lower case) and never
raise: they return ``False`` for anything malformed.
"""

from __future__ import annotations

import re

_Y_WEIGHTS = (7, 9, 10, 5, 8, 4, 2)
_REF_WEIGHTS = (7, 3, 1)

IBAN_LENGTHS = {
    "FI": 18,
    "SE": 24,
    "NO": 15,
    "DK": 18,
    "EE": 20,
    "DE": 22,
    "NL": 18,
    "GB": 22,
    "FR": 27,
}


def _compact(value: str) -> str:
    return re.sub(r"[\s\-.]", "", value).upper()


def y_tunnus_check_digit(body: str) -> int | None:
    """Check digit for a 7-digit Y-tunnus body, or ``None`` when no valid id exists."""
    if not re.fullmatch(r"\d{7}", body):
        raise ValueError(f"Y-tunnus body must be 7 digits, got {body!r}")
    remainder = sum(int(d) * w for d, w in zip(body, _Y_WEIGHTS, strict=True)) % 11
    if remainder == 1:
        return None
    return 0 if remainder == 0 else 11 - remainder


def is_valid_y_tunnus(value: str) -> bool:
    """``1234567-8``, ``12345678`` or the VAT form ``FI12345678``."""
    digits = _compact(value)
    if digits.startswith("FI"):
        digits = digits[2:]
    if not re.fullmatch(r"\d{8}", digits):
        return False
    return y_tunnus_check_digit(digits[:7]) == int(digits[7])


def y_tunnus_to_vat_id(value: str) -> str:
    """``1234567-8`` -> ``FI12345678``; raises ``ValueError`` on an invalid id."""
    if not is_valid_y_tunnus(value):
        raise ValueError(f"invalid Y-tunnus: {value!r}")
    digits = _compact(value).removeprefix("FI")
    return f"FI{digits}"


def vat_id_to_y_tunnus(value: str) -> str:
    """``FI12345678`` -> ``1234567-8``; raises ``ValueError`` on an invalid id."""
    vat = y_tunnus_to_vat_id(value)
    return f"{vat[2:9]}-{vat[9]}"


def reference_check_digit(base: str) -> int:
    """7-3-1 check digit for a Finnish payment reference base (2-19 digits)."""
    if not re.fullmatch(r"\d{2,19}", base):
        raise ValueError(f"reference base must be 2-19 digits, got {base!r}")
    total = sum(int(d) * _REF_WEIGHTS[i % 3] for i, d in enumerate(reversed(base)))
    return (10 - total % 10) % 10


def make_reference(base: int | str) -> str:
    """Append the check digit: ``1234`` -> ``12344``."""
    base = str(base)
    return base + str(reference_check_digit(base))


def is_valid_fi_reference(value: str) -> bool:
    digits = _compact(value).lstrip("0") or "0"
    if not re.fullmatch(r"\d{4,20}", digits):
        return False
    return reference_check_digit(digits[:-1]) == int(digits[-1])


def _mod97(text: str) -> int:
    """ISO 7064 mod 97-10 over letters mapped to 10..35."""
    numeric = "".join(str(int(ch, 36)) for ch in text)
    return int(numeric) % 97


def make_rf_reference(fi_reference: str) -> str:
    """ISO 11649 RF reference for a national reference: ``12344`` -> ``RF0412344``."""
    body = _compact(fi_reference)
    if not re.fullmatch(r"[0-9A-Z]{1,21}", body):
        raise ValueError(f"cannot build an RF reference from {fi_reference!r}")
    check = 98 - _mod97(body + "RF00")
    return f"RF{check:02d}{body}"


def is_valid_rf_reference(value: str) -> bool:
    ref = _compact(value)
    if not re.fullmatch(r"RF\d{2}[0-9A-Z]{1,21}", ref):
        return False
    return _mod97(ref[4:] + ref[:4]) == 1


def is_valid_payment_reference(value: str) -> bool:
    """A Finnish viitenumero or an RF creditor reference."""
    ref = _compact(value)
    return is_valid_rf_reference(ref) if ref.startswith("RF") else is_valid_fi_reference(ref)


def make_iban(country: str, bban: str) -> str:
    """IBAN with computed check digits, e.g. ``make_iban("FI", "21234560000785")``."""
    country, bban = country.upper(), _compact(bban)
    check = 98 - _mod97(bban + country + "00")
    return f"{country}{check:02d}{bban}"


def is_valid_iban(value: str) -> bool:
    iban = _compact(value)
    if not re.fullmatch(r"[A-Z]{2}\d{2}[0-9A-Z]{8,30}", iban):
        return False
    expected = IBAN_LENGTHS.get(iban[:2])
    if expected is not None and len(iban) != expected:
        return False
    return _mod97(iban[4:] + iban[:4]) == 1


def format_iban(value: str) -> str:
    """Print form in groups of four: ``FI21 1234 5600 0007 85``."""
    iban = _compact(value)
    return " ".join(iban[i : i + 4] for i in range(0, len(iban), 4))
