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
An optional ``goods_receipt`` column (``yes`` default, ``no``) marks lines that
never get a goods receipt, such as consulting hours or a subscription; the
three-way match leaves them to the two-way checks.
PO numbers and VAT ids are compared without spaces, dashes and case, descriptions
without case and repeated whitespace.
"""

from __future__ import annotations

import csv
import io
import json
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import TYPE_CHECKING

from .suppliers import normalise_vat_id
from .validation import Issue

if TYPE_CHECKING:
    from .goods_receipts import GoodsReceiptRegister
    from .schema import Invoice

PRICE_TOLERANCE = Decimal("0.005")
"""A unit price may be up to 0.5 % above the order (rounding in the supplier's system)."""
REQUIRED_COLUMNS = ("po_number", "supplier_vat_id", "description", "quantity", "unit_price")
COLUMNS = (
    "po_number",
    "supplier_vat_id",
    "currency",
    "description",
    "quantity",
    "unit_price",
    "goods_receipt",
)
NO = frozenset({"no", "n", "false", "0", "ei"})
YES = frozenset({"", "yes", "y", "true", "1", "kyllä", "kylla"})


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
    receipt_required: bool = True
    """False for services: billed without a goods receipt in a three-way match."""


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
            flag = row.get("goods_receipt", "").casefold()
            if flag not in YES | NO:
                raise PurchaseOrderError(f"line {n}: goods_receipt {flag!r} is not yes or no")
            order.lines.append(
                OrderLine(
                    row["description"],
                    quantity,
                    _decimal(row["unit_price"], "unit_price", n),
                    receipt_required=flag not in NO,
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
                        "yes" if ln.receipt_required else "no",
                    ]
                )
        return buf.getvalue()


class BilledLedger:
    """Units already billed per order line, kept in a JSONL file between runs.

    One row per exported invoice line that cites an order::

        {"po_number": "PO4500012", "description": "torque wrench", "quantity": "10",
         "source": "inv-001.pdf"}

    A credit note is recorded with a negative quantity, so credited units can be
    billed again. Like the duplicate ledger, rows are only appended by ``save``,
    after the export is written.
    """

    def __init__(self, path: str | Path | None = None) -> None:
        self._path = Path(path) if path else None
        self._billed: dict[tuple[str, str], Decimal] = {}
        self._new: list[dict[str, str]] = []
        if self._path and self._path.exists():
            for line in self._path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    row = json.loads(line)
                    self._add(row["po_number"], row["description"], Decimal(row["quantity"]))

    def _add(self, po_key: str, description_key: str, quantity: Decimal) -> None:
        key = (po_key, description_key)
        self._billed[key] = self._billed.get(key, Decimal(0)) + quantity

    def billed(self, po_number: str | None, description: str) -> Decimal:
        key = (normalise_po(po_number), normalise_description(description))
        return self._billed.get(key, Decimal(0))

    def record(self, invoice: Invoice, source: str) -> None:
        """Count the invoice's lines against its order (nothing when it cites none)."""
        po_key = normalise_po(invoice.po_number)
        if not po_key:
            return
        sign = -1 if invoice.document_type == "credit_note" else 1
        for line in invoice.line_items:
            key = normalise_description(line.description)
            self._add(po_key, key, sign * line.quantity)
            row = {"po_number": po_key, "description": key, "quantity": str(sign * line.quantity)}
            self._new.append(row | {"source": source})

    def save(self) -> None:
        if self._path is None or not self._new:
            return
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with self._path.open("a", encoding="utf-8") as fh:
            for row in self._new:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        self._new.clear()


def po_issues(
    invoice: Invoice,
    register: PurchaseOrderRegister,
    price_tolerance: Decimal = PRICE_TOLERANCE,
    ledger: BilledLedger | None = None,
    receipts: GoodsReceiptRegister | None = None,
) -> list[Issue]:
    """Two-way match of the invoice against its purchase order, three-way with ``receipts``.

    - no PO number on the invoice, or one that is not in the register: warning
      (a misread number, or an order placed outside the purchasing system)
    - the PO belongs to another supplier, or is in another currency: **error**
    - a unit price above the agreed price (beyond ``price_tolerance``): **error**
    - more units billed than ordered, summed over the invoice's lines: **error**
    - a line that is not on the order: warning
    - with ``receipts``: more units billed than received (goods still on the way,
      or never delivered): **error**, unless more than the order was billed already;
      order lines marked ``goods_receipt=no`` are not checked against receipts

    A price *below* the order is fine. Credit notes are only matched on PO,
    supplier and currency.
    With a ``ledger`` the units billed on earlier (exported) invoices count
    towards the ordered quantity. Like the supplier checks these are not sent
    back to Claude.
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
        earlier = ledger.billed(order.po_number, ordered.description) if ledger else Decimal(0)
        billed[key] = billed.get(key, earlier) + line.quantity
        before = f", {earlier} of them on earlier invoices" if earlier else ""
        if billed[key] > ordered.quantity:
            issues.append(
                Issue(
                    f"line_items.{i}.quantity",
                    f"{billed[key]} x {ordered.description!r} billed{before}, "
                    f"{ordered.quantity} ordered",
                )
            )
        elif receipts is not None and ordered.receipt_required:
            received = receipts.received(order.po_number, ordered.description)
            if billed[key] > received:
                none_yet = (
                    "" if receipts.has_order(order.po_number) else ", nothing received on the order"
                )
                issues.append(
                    Issue(
                        f"line_items.{i}.quantity",
                        f"{billed[key]} x {ordered.description!r} billed{before}, "
                        f"{received} received{none_yet}",
                    )
                )
    return issues
