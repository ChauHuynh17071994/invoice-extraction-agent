"""Invoice schema: the structured output every extractor must produce.

Money is ``Decimal`` so totals can be checked exactly (no float drift). The
schema only checks shape and per-field sanity; cross-field arithmetic
(lines -> subtotal -> VAT -> total) lives in the validation layer so it can
report every mismatch instead of failing on the first.

Credit notes carry negative line amounts and totals (positive quantity, negative
unit price), so summing exported documents gives the net amount owed. Which
signs are allowed depends on ``document_type`` and is checked in validation.
"""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

_CURRENCY = re.compile(r"^[A-Z]{3}$")


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Party(_Model):
    """Supplier or buyer."""

    name: str = Field(min_length=1)
    vat_id: str | None = None
    """VAT number as printed, e.g. ``FI12345678``."""
    address: str | None = None

    @field_validator("vat_id")
    @classmethod
    def _normalise_vat_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        compact = re.sub(r"[\s.\-]", "", value).upper()
        return compact or None


class LineItem(_Model):
    description: str = Field(min_length=1)
    quantity: Decimal = Field(gt=0)
    unit_price: Decimal
    """Net price per unit, excluding VAT."""
    vat_rate: Decimal = Field(ge=0, le=100)
    """Percent, e.g. ``25.5`` for Finnish standard VAT."""
    amount: Decimal
    """Net line amount (quantity x unit price) as printed on the invoice."""


class CashDiscount(_Model):
    """Early-payment discount (kassa-alennus / käteisalennus): ``percent`` off if paid
    within ``days`` of the issue date, e.g. ``2 % 10 days, net 30``."""

    percent: Decimal = Field(gt=0, le=10)
    """Percent of the amount payable, e.g. ``2``; more than 10 % is not a payment term."""
    days: int = Field(gt=0, le=90)
    """Days from the issue date during which the discount applies."""


class Invoice(_Model):
    document_type: Literal["invoice", "credit_note"] = "invoice"
    """``credit_note`` (hyvityslasku) when the document gives money back."""
    supplier: Party
    buyer: Party | None = None
    invoice_number: str = Field(min_length=1)
    issue_date: date
    due_date: date | None = None
    currency: str = "EUR"
    line_items: list[LineItem] = Field(min_length=1)
    subtotal: Decimal
    """Sum of net line amounts."""
    vat_total: Decimal
    total: Decimal
    """Amount payable including VAT."""
    payment_reference: str | None = None
    iban: str | None = None
    cash_discount: CashDiscount | None = None
    """Early-payment discount from the payment terms, when the invoice offers one."""
    po_number: str | None = None
    """The buyer's purchase order number as printed (PO, tilausnumero), for matching."""

    @field_validator("currency")
    @classmethod
    def _currency_code(cls, value: str) -> str:
        code = value.upper()
        if not _CURRENCY.match(code):
            raise ValueError(f"currency must be an ISO 4217 code like EUR, got {value!r}")
        return code

    @field_validator("po_number")
    @classmethod
    def _strip_po_number(cls, value: str | None) -> str | None:
        return None if value is None else " ".join(value.split()) or None

    @field_validator("iban")
    @classmethod
    def _compact_iban(cls, value: str | None) -> str | None:
        return None if value is None else re.sub(r"\s", "", value).upper() or None

    def to_json_dict(self) -> dict:
        """JSON-safe dict: dates as ISO strings, money as strings (no float rounding)."""
        return self.model_dump(mode="json")
