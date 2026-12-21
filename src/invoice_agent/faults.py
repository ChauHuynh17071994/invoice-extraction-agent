"""Inject known extraction errors, to measure what the checks and review queue catch.

Each fault takes a *correct* invoice and returns a copy with one realistic
mistake: a misread digit, swapped dates, a lost line. The result still
satisfies the schema, because a schema error would be caught anyway; these are
the plausible-looking errors that reach the ERP unless something flags them.

A fault returns ``None`` when it does not apply (no due date to lose, only one
line, ...), so detection rates are only counted over invoices where the error
could really be injected.
"""

from __future__ import annotations

import random
from collections.abc import Callable
from datetime import timedelta
from decimal import Decimal

from .finnish import make_iban
from .schema import Invoice

Fault = Callable[[Invoice, random.Random], Invoice | None]


def _misread_digit(text: str, rng: random.Random, start: int = 0) -> str:
    """Replace one digit (at or after ``start``) with a different one."""
    spots = [i for i, c in enumerate(text) if c.isdigit() and i >= start]
    i = rng.choice(spots)
    wrong = rng.choice([d for d in "0123456789" if d != text[i]])
    return text[:i] + wrong + text[i + 1 :]


def _money_digit(field: str) -> Fault:
    def fault(inv: Invoice, rng: random.Random) -> Invoice:
        return inv.model_copy(
            update={field: Decimal(_misread_digit(str(getattr(inv, field)), rng))}
        )

    return fault


def _text_digit(field: str, start: int = 0) -> Fault:
    def fault(inv: Invoice, rng: random.Random) -> Invoice | None:
        value = getattr(inv, field)
        if value is None:
            return None
        return inv.model_copy(update={field: _misread_digit(value, rng, start)})

    return fault


def _supplier_vat_digit(inv: Invoice, rng: random.Random) -> Invoice | None:
    if inv.supplier.vat_id is None:
        return None
    vat = _misread_digit(inv.supplier.vat_id, rng)
    return inv.model_copy(update={"supplier": inv.supplier.model_copy(update={"vat_id": vat})})


def _day_month_swapped(inv: Invoice, rng: random.Random) -> Invoice | None:
    d = inv.issue_date
    if d.day > 12 or d.day == d.month:
        return None
    return inv.model_copy(update={"issue_date": d.replace(month=d.day, day=d.month)})


def _dates_swapped(inv: Invoice, rng: random.Random) -> Invoice | None:
    if inv.due_date is None or inv.due_date == inv.issue_date:
        return None
    return inv.model_copy(update={"issue_date": inv.due_date, "due_date": inv.issue_date})


def _due_date_invented(inv: Invoice, rng: random.Random) -> Invoice | None:
    if inv.due_date is not None:
        return None
    return inv.model_copy(update={"due_date": inv.issue_date + timedelta(days=30)})


def _due_date_lost(inv: Invoice, rng: random.Random) -> Invoice | None:
    return None if inv.due_date is None else inv.model_copy(update={"due_date": None})


def _currency_lost(inv: Invoice, rng: random.Random) -> Invoice | None:
    """The extractor falls back to the EUR default although another currency is printed."""
    return None if inv.currency == "EUR" else inv.model_copy(update={"currency": "EUR"})


def _line_lost(inv: Invoice, rng: random.Random) -> Invoice | None:
    if len(inv.line_items) < 2:
        return None
    lines = list(inv.line_items)
    lines.pop(rng.randrange(len(lines)))
    return inv.model_copy(update={"line_items": lines})


def _line_repeated(inv: Invoice, rng: random.Random) -> Invoice:
    return inv.model_copy(update={"line_items": [*inv.line_items, rng.choice(inv.line_items)]})


def _quantity_price_swapped(inv: Invoice, rng: random.Random) -> Invoice | None:
    i = rng.randrange(len(inv.line_items))
    line = inv.line_items[i]
    if line.quantity == line.unit_price:
        return None
    lines = list(inv.line_items)
    lines[i] = line.model_copy(update={"quantity": line.unit_price, "unit_price": line.quantity})
    return inv.model_copy(update={"line_items": lines})


def _buyer_invented(inv: Invoice, rng: random.Random) -> Invoice | None:
    if inv.buyer is None:
        return None
    buyer = inv.buyer.model_copy(update={"name": "Example Customer Ltd"})
    return inv.model_copy(update={"buyer": buyer})


def _supplier_buyer_swapped(inv: Invoice, rng: random.Random) -> Invoice | None:
    """Both names are printed on the page, just in the other role."""
    if inv.buyer is None:
        return None
    return inv.model_copy(
        update={
            "supplier": inv.supplier.model_copy(update={"name": inv.buyer.name}),
            "buyer": inv.buyer.model_copy(update={"name": inv.supplier.name}),
        }
    )


def _descriptions_swapped(inv: Invoice, rng: random.Random) -> Invoice | None:
    """Two lines trade descriptions; every amount still adds up."""
    if len(inv.line_items) < 2:
        return None
    lines = list(inv.line_items)
    i, j = rng.sample(range(len(lines)), 2)
    a, b = lines[i], lines[j]
    lines[i] = a.model_copy(update={"description": b.description})
    lines[j] = b.model_copy(update={"description": a.description})
    return inv.model_copy(update={"line_items": lines})


def _iban_redirected(inv: Invoice, rng: random.Random) -> Invoice | None:
    """Invoice redirection fraud: another account with *valid* check digits.

    Not an extraction error but a doctored PDF, and the extractor reads it
    correctly. Included because it is what the review queue exists to stop.
    """
    if inv.iban is None:
        return None
    country = inv.iban[:2] if inv.iban[:2].isalpha() else "FI"
    length = len(inv.iban) - 4
    while True:
        bban = "".join(rng.choice("0123456789") for _ in range(length))
        other = make_iban(country, bban)
        if other != inv.iban:
            return inv.model_copy(update={"iban": other})


def _reference_as_number(inv: Invoice, rng: random.Random) -> Invoice | None:
    """Right value, wrong field: the payment reference recorded as the invoice number."""
    if inv.payment_reference is None:
        return None
    return inv.model_copy(update={"invoice_number": inv.payment_reference})


FAULTS: dict[str, Fault] = {
    "total: misread digit": _money_digit("total"),
    "VAT total: misread digit": _money_digit("vat_total"),
    "IBAN: misread digit": _text_digit("iban", start=2),
    "IBAN: replaced by another valid account": _iban_redirected,
    "payment reference: misread digit": _text_digit("payment_reference"),
    "supplier VAT id: misread digit": _supplier_vat_digit,
    "invoice number: misread digit": _text_digit("invoice_number"),
    "invoice number: took the payment reference": _reference_as_number,
    "issue date: day and month swapped": _day_month_swapped,
    "issue and due date swapped": _dates_swapped,
    "due date: invented": _due_date_invented,
    "due date: lost": _due_date_lost,
    "currency: lost, EUR assumed": _currency_lost,
    "buyer: invented": _buyer_invented,
    "supplier and buyer names swapped": _supplier_buyer_swapped,
    "line item: lost": _line_lost,
    "line item: repeated": _line_repeated,
    "line item: quantity and price swapped": _quantity_price_swapped,
    "line item: descriptions swapped": _descriptions_swapped,
}


DOCUMENT_FAULTS = frozenset({"IBAN: replaced by another valid account"})
"""Faults in the document itself, not in the extraction: the page shows the wrong value
too, so grounding against the text cannot notice them (see ``reprint``)."""


def reprint(text: str, original: Invoice, broken: Invoice) -> str:
    """The source text as it would read if the document carried ``broken``'s IBAN."""
    if original.iban and broken.iban and original.iban in text:
        return text.replace(original.iban, broken.iban)
    return text


def inject(name: str, invoice: Invoice, seed: int) -> Invoice | None:
    """Apply fault ``name`` reproducibly; ``None`` when it does not apply to this invoice."""
    return FAULTS[name](invoice, random.Random(f"{name}:{seed}"))
