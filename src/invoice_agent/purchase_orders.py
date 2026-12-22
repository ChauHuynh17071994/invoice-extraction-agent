"""Purchase orders: what the buyer actually ordered, to match invoices against.

Accounts payable pays an invoice when it matches its purchase order (a
*two-way match*: invoice against order; a three-way match adds the goods
receipt). The errors this catches are invisible to arithmetic: a unit price
above the agreed one, more units billed than ordered, a line nobody ordered.
Every sum on such an invoice adds up.

The register is a CSV export of open order lines, one row per line:

    po_number;supplier_vat_id;currency;description;quantity;unit_price
    PO-4500012;FI07375462;EUR;Torque wrench;10;45.50
    PO-4500012;FI07375462;EUR;Safety gloves (pair);40;6.90

``;`` and ``,`` are both accepted as delimiters; ``currency`` defaults to EUR.
PO numbers and VAT ids are compared without spaces, dashes and case, descriptions
without case and repeated whitespace.
"""

from __future__ import annotations

import csv
import io
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import TYPE_CHECKING

from .suppliers import normalise_vat_id
from .validation import Issue

if TYPE_CHECKING:
    from .schema import Invoice

PRICE_TOLERANCE = Decimal("0.005")
"""A unit price may be up to 0.5 % above the order (rounding in the supplier's system)."""
REQUIRED_COLUMNS = ("po_number", "supplier_vat_id", "description", "quantity", "unit_price")
COLUMNS = ("po_number", "supplier_vat_id", "currency", "description", "quantity", "unit_price")


def normalise_po(value: str | None) -> str:
    """``po 4500012``, ``PO-4500012`` and ``PO4500012`` are the same order."""
    return re.sub(r"[\s\-]", "", value or "").upper()


def normalise_description(value: str | None) -> str:
    return " ".join((value or "").split()).casefold()


@dataclass(frozen=True)
class OrderLine:
    description: str
    quantity: Decimal
    unit_price: Decimal
    """Agreed net price per unit."""


@dataclass
class PurchaseOrder:
    po_number: str
    supplier_vat_id: str
    currency: str = "EUR"
    lines: list[OrderLine] = field(default_factory=list)

    def line_for(self, description: str) -> OrderLine | None:
        key = normalise_description(description)
        return next((ln for ln in self.lines if normalise_description(ln.description) == key), None)


class PurchaseOrderError(ValueError):
    """The purchase order file cannot be used (missing columns, bad numbers, mixed headers)."""


def _decimal(text: str, column: str, line: int) -> Decimal:
    try:
        value = Decimal(text.replace(",", ".")) if text else None
    except InvalidOperation:
        value = None
    if value is None or not value.is_finite():
        raise PurchaseOrderError(f"line {line}: {column} {text!r} is not a number")
    return value


@dataclass
class PurchaseOrderRegister:
    orders: dict[str, PurchaseOrder]
    """Keyed by the normalised PO number."""

    def __len__(self) -> int:
        return len(self.orders)

    def get(self, po_number: str | None) -> PurchaseOrder | None:
        key = normalise_po(po_number)
        return self.orders.get(key) if key else None

    @classmethod
    def from_rows(cls, rows: Iterable[dict[str, str]]) -> PurchaseOrderRegister:
        orders: dict[str, PurchaseOrder] = {}
        for n, row in enumerate(rows, start=2):  # line 1 is the header
            row = {(k or "").strip().lower(): (v or "").strip() for k, v in row.items()}
            key = normalise_po(row.get("po_number"))
            if not key or not row.get("description"):
                raise PurchaseOrderError(f"line {n}: po_number and description are required")
            vat = normalise_vat_id(row.get("supplier_vat_id"))
            currency = (row.get("currency") or "EUR").upper()
            order = orders.setdefault(key, PurchaseOrder(row["po_number"], vat, currency))
            if (order.supplier_vat_id, order.currency) != (vat, currency):
                raise PurchaseOrderError(
                    f"line {n}: {row['po_number']} has another supplier or currency "
                    "than its first line"
                )
            quantity = _decimal(row.get("quantity", ""), "quantity", n)
            if quantity <= 0:
                raise PurchaseOrderError(f"line {n}: quantity must be positive")
            order.lines.append(
                OrderLine(
                    row["description"], quantity, _decimal(row["unit_price"], "unit_price", n)
                )
            )
        return cls(orders)

    @classmethod
    def from_csv(cls, text: str) -> PurchaseOrderRegister:
        text = text.lstrip("\ufeff")
        first = text.splitlines()[0] if text.strip() else ""
        delimiter = ";" if first.count(";") >= first.count(",") else ","
        reader = csv.DictReader(io.StringIO(text), delimiter=delimiter)
        columns = {(c or "").strip().lower() for c in reader.fieldnames or []}
        if missing := [c for c in REQUIRED_COLUMNS if c not in columns]:
            raise PurchaseOrderError(f"purchase orders are missing column(s): {', '.join(missing)}")
        return cls.from_rows(reader)

    @classmethod
    def load(cls, path: str | Path) -> PurchaseOrderRegister:
        return cls.from_csv(Path(path).read_text(encoding="utf-8"))

    def to_csv(self, delimiter: str = ";") -> str:
        buf = io.StringIO()
        writer = csv.writer(buf, delimiter=delimiter, lineterminator="\n")
        writer.writerow(COLUMNS)
        for order in self.orders.values():
            for ln in order.lines:
                writer.writerow(
                    [
                        order.po_number,
                        order.supplier_vat_id,
                        order.currency,
                        ln.description,
                        format(ln.quantity.normalize(), "f"),
                        format(ln.unit_price, "f"),
                    ]
                )
        return buf.getvalue()


def po_issues(
    invoice: Invoice,
    register: PurchaseOrderRegister,
    price_tolerance: Decimal = PRICE_TOLERANCE,
) -> list[Issue]:
    """Two-way match of the invoice against its purchase order.

    - no PO number on the invoice, or one that is not in the register: warning
      (a misread number, or an order placed outside the purchasing system)
    - the PO belongs to another supplier, or is in another currency: **error**
    - a unit price above the agreed price (beyond ``price_tolerance``): **error**
    - more units billed than ordered, summed over the invoice's lines: **error**
    - a line that is not on the order: warning

    A price *below* the order is fine. Credit notes are only matched on PO,
    supplier and currency. Units billed on earlier invoices against the same
    order are not tracked yet, so a second invoice for the full quantity passes.
    Like the supplier checks these are not sent back to Claude.
    """
    if not invoice.po_number:
        return [Issue("po_number", "no purchase order number on the invoice", "warning")]
    order = register.get(invoice.po_number)
    if order is None:
        return [Issue("po_number", f"purchase order {invoice.po_number} is not open", "warning")]
    issues: list[Issue] = []
    vat = normalise_vat_id(invoice.supplier.vat_id)
    if order.supplier_vat_id and vat and vat != order.supplier_vat_id:
        issues.append(
            Issue(
                "po_number",
                f"purchase order {order.po_number} was placed with {order.supplier_vat_id}, "
                f"not {vat}",
            )
        )
    if invoice.currency != order.currency:
        issues.append(
            Issue(
                "currency",
                f"purchase order {order.po_number} is in {order.currency}, "
                f"the invoice in {invoice.currency}",
            )
        )
    if invoice.document_type == "credit_note":
        return issues
    billed: dict[str, Decimal] = {}
    for i, line in enumerate(invoice.line_items):
        ordered = order.line_for(line.description)
        if ordered is None:
            issues.append(
                Issue(
                    f"line_items.{i}",
                    f"{line.description!r} is not on purchase order {order.po_number}",
                    "warning",
                )
            )
            continue
        limit = ordered.unit_price * (1 + price_tolerance)
        if line.unit_price > limit:
            issues.append(
                Issue(
                    f"line_items.{i}.unit_price",
                    f"unit price {line.unit_price} is above the ordered {ordered.unit_price}",
                )
            )
        key = normalise_description(ordered.description)
        billed[key] = billed.get(key, Decimal(0)) + line.quantity
        if billed[key] > ordered.quantity:
            issues.append(
                Issue(
                    f"line_items.{i}.quantity",
                    f"{billed[key]} x {ordered.description!r} billed, {ordered.quantity} ordered",
                )
            )
    return issues
