"""Extractor interface and the offline rule-based baseline.

An extractor turns invoice text into an ``Invoice``. The baseline uses
regular expressions tuned to common invoice wording; it needs no API key, so
it runs in CI and gives the LLM extractor a floor to beat.
"""

from __future__ import annotations

import contextlib
import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Protocol

from pydantic import ValidationError

from .schema import Invoice


class ExtractionError(ValueError):
    """The extractor could not produce a schema-valid invoice."""

    def __init__(self, message: str, partial: dict[str, Any] | None = None):
        super().__init__(message)
        self.partial = partial or {}


class Extractor(Protocol):
    name: str

    def extract(self, text: str) -> Invoice: ...


_DATE_FORMATS = ("%Y-%m-%d", "%d.%m.%Y", "%d %b %Y", "%d/%m/%Y")
_MONEY = r"-?\d{1,3}(?:[ ,.]\d{3})*(?:[.,]\d{2})|-?\d+(?:[.,]\d{2})"


def parse_money(text: str) -> Decimal:
    """Parse ``1,234.50``, ``1 234,50``, ``1.234,50`` or ``1234.50``."""
    s = text.strip().replace(" ", " ").replace(" ", "")
    s = s.replace(".", "").replace(",", ".") if re.search(r",\d{2}$", s) else s.replace(",", "")
    try:
        return Decimal(s)
    except InvalidOperation as exc:
        raise ValueError(f"not an amount: {text!r}") from exc


def parse_date(text: str) -> date:
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(text.strip(), fmt).date()
        except ValueError:
            continue
    raise ValueError(f"unrecognised date: {text!r}")


def _field(text: str, *labels: str) -> str | None:
    for label in labels:
        m = re.search(rf"^\s*{label}\s*:?\s*(.+?)\s*$", text, re.IGNORECASE | re.MULTILINE)
        if m:
            return m.group(1)
    return None


_LINE = re.compile(
    rf"^\s*(?P<desc>\S.*?)\s{{2,}}(?P<qty>\d+(?:[.,]\d+)?)\s+(?P<unit>{_MONEY})\s+"
    rf"(?P<vat>\d+(?:[.,]\d+)?)\s+(?P<amount>{_MONEY})\s*$"
)


CREDIT_NOTE = re.compile(
    r"\b(?:credit note|credit memo|hyvityslasku|kreditnota|kreditfaktura)", re.I
)
"""Wording that marks a document as a credit note (English, Finnish, Swedish)."""


PO_LABELS = (
    r"PO number",
    r"PO no\.?",
    r"Purchase order(?: no\.?| number)?",
    r"Your order(?: no\.?| number)?",
    r"Order (?:no\.?|number)",
    r"Tilausnumero",
    r"Tilausnro",
    r"Ostotilaus",
)
"""Labels for the buyer's purchase order number (English and Finnish)."""


TERMS_LABELS = (r"Payment terms", r"Terms of payment", r"Terms", r"Maksuehto", r"Maksuehdot")
"""Labels of the payment terms line (English and Finnish)."""
_DISCOUNT = re.compile(
    r"(?P<pct>\d{1,2}(?:[.,]\d{1,2})?)\s*%\s*(?P<days>\d{1,2})\s*(?:days?|pv|d)\b"
    r"|\b(?P<pct2>\d{1,2}(?:\.\d{1,2})?)/(?P<days2>\d{1,2})\s*,?\s*net\b",
    re.IGNORECASE,
)


def parse_cash_discount(terms: str) -> dict[str, Any] | None:
    """``2 % 10 days, net 30`` / ``2 % 8 pv, 14 pv netto`` / ``2/10 net 30`` -> percent, days.

    Terms without a discount (``14 days net``) give ``None``.
    """
    m = _DISCOUNT.search(terms)
    if not m:
        return None
    pct, days = (m["pct"], m["days"]) if m["pct"] else (m["pct2"], m["days2"])
    return {"percent": Decimal(pct.replace(",", ".")), "days": int(days)}


class RegexExtractor:
    """Rule-based baseline for invoices whose text came from layout-mode extraction."""

    name = "regex-baseline"

    def extract(self, text: str) -> Invoice:
        lines = [line for line in text.splitlines() if line.strip()]
        data: dict[str, Any] = {}
        if lines and CREDIT_NOTE.search(lines[0]):
            data["document_type"] = "credit_note"
        if len(lines) > 1:
            data["supplier"] = {"name": lines[1].strip()}
            if len(lines) > 2 and not re.match(r"\s*VAT", lines[2]):
                data["supplier"]["address"] = lines[2].strip()
            vat = _field(text, "VAT ID", "VAT number", "Y-tunnus", "ALV-tunniste")
            if vat:
                data["supplier"]["vat_id"] = vat
        for i, line in enumerate(lines):
            if re.match(r"\s*(Bill to|Asiakas / Customer|Customer)\s*:", line, re.IGNORECASE):
                if i + 1 < len(lines):
                    data["buyer"] = {"name": lines[i + 1].strip()}
                    nxt = lines[i + 2] if i + 2 < len(lines) else ""
                    if nxt and ":" not in nxt:
                        data["buyer"]["address"] = nxt.strip()
                break
        data["invoice_number"] = _field(
            text,
            "Invoice number",
            "Invoice no",
            "Laskun numero",
            "Laskun nro",
            "Credit note number",
            "Hyvityslaskun nro",
        )
        for key, labels in (
            ("issue_date", ("Invoice date", "Date", "Päiväys", "Laskun pvm")),
            ("due_date", ("Due date", "Eräpäivä", "Maksettava viimeistään")),
        ):
            raw = _field(text, *labels)
            if raw:
                with contextlib.suppress(ValueError):
                    data[key] = parse_date(raw)
        ref = _field(text, "Reference", "Viitenumero", "Viite")
        if ref and ref != "-":
            data["payment_reference"] = ref.replace(" ", "")
        po = _field(text, *PO_LABELS)
        if po and po != "-":
            data["po_number"] = po
        terms = _field(text, *TERMS_LABELS)
        if terms and (discount := parse_cash_discount(terms)):
            data["cash_discount"] = discount
        iban = _field(text, "IBAN")
        if iban:
            data["iban"] = iban
        data["line_items"] = [
            {
                "description": m["desc"].strip(),
                "quantity": Decimal(m["qty"].replace(",", ".")),
                "unit_price": parse_money(m["unit"]),
                "vat_rate": Decimal(m["vat"].replace(",", ".")),
                "amount": parse_money(m["amount"]),
            }
            for m in (_LINE.match(line) for line in lines)
            if m
        ]
        for key, pattern in (
            ("subtotal", r"(?:Subtotal|Veroton yhteensä)"),
            ("vat_total", r"(?:VAT|ALV yhteensä)"),
            ("total", r"(?:Total|Maksettava)(?:\s+(?P<cur>[A-Z]{3}))?"),
        ):
            m = re.search(rf"^\s*{pattern}\s+(?P<v>{_MONEY})\s*$", text, re.MULTILINE)
            if m:
                data[key] = parse_money(m["v"])
                if key == "total" and m["cur"]:
                    data["currency"] = m["cur"]
        data = {k: v for k, v in data.items() if v is not None}
        try:
            return Invoice.model_validate(data)
        except ValidationError as exc:
            raise ExtractionError(f"{self.name}: {exc.error_count()} schema errors", data) from exc
