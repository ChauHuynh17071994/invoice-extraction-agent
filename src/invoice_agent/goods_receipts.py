"""Goods receipts: what actually arrived against each purchase order line.

The third leg of a *three-way match*. The order says what was agreed, the goods
receipt says what the warehouse booked in, and the invoice may only bill up to
the received quantity. Billing for goods that are still on the way is the most
common reason an invoice is blocked in accounts payable, and nothing on the
invoice itself shows it.

The register is a CSV export of receipt lines; a line may appear several times
(one row per delivery) and a return to the supplier is a negative row:

    po_number;description;quantity;received_on
    PO-4500012;Torque wrench;6;2026-12-10
    PO-4500012;Torque wrench;4;2026-12-17
    PO-4500012;Safety gloves (pair);-2;2026-12-18

``;`` and ``,`` are both accepted as delimiters; ``received_on`` is optional
and only kept for people reading the file. PO numbers and descriptions are
compared like in the purchase order register.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path

from .purchase_orders import normalise_description, normalise_po

REQUIRED_COLUMNS = ("po_number", "description", "quantity")
COLUMNS = ("po_number", "description", "quantity", "received_on")


class GoodsReceiptError(ValueError):
    """The goods receipt file cannot be used (missing columns, bad numbers)."""


@dataclass(frozen=True)
class ReceiptLine:
    po_number: str
    description: str
    quantity: Decimal
    received_on: str = ""


class GoodsReceiptRegister:
    """Received quantities summed per order line (deliveries minus returns)."""

    def __init__(self, lines: Iterable[ReceiptLine] = ()) -> None:
        self.lines = list(lines)
        self._received: dict[tuple[str, str], Decimal] = {}
        self._orders: set[str] = set()
        for line in self.lines:
            po_key = normalise_po(line.po_number)
            key = (po_key, normalise_description(line.description))
            self._received[key] = self._received.get(key, Decimal(0)) + line.quantity
            self._orders.add(po_key)

    def __len__(self) -> int:
        """Number of receipt rows."""
        return len(self.lines)

    def received(self, po_number: str | None, description: str) -> Decimal:
        """Units booked in for this order line so far (0 when nothing arrived)."""
        key = (normalise_po(po_number), normalise_description(description))
        return max(self._received.get(key, Decimal(0)), Decimal(0))

    def has_order(self, po_number: str | None) -> bool:
        """Whether anything at all was received against this order."""
        return normalise_po(po_number) in self._orders

    @classmethod
    def from_rows(cls, rows: Iterable[dict[str, str]]) -> GoodsReceiptRegister:
        lines = []
        for n, row in enumerate(rows, start=2):  # line 1 is the header
            row = {(k or "").strip().lower(): (v or "").strip() for k, v in row.items()}
            if not normalise_po(row.get("po_number")) or not row.get("description"):
                raise GoodsReceiptError(f"line {n}: po_number and description are required")
            text = row.get("quantity", "")
            try:
                quantity = Decimal(text.replace(",", ".")) if text else None
            except InvalidOperation:
                quantity = None
            if quantity is None or not quantity.is_finite():
                raise GoodsReceiptError(f"line {n}: quantity {text!r} is not a number")
            lines.append(
                ReceiptLine(
                    row["po_number"], row["description"], quantity, row.get("received_on", "")
                )
            )
        return cls(lines)

    @classmethod
    def from_csv(cls, text: str) -> GoodsReceiptRegister:
        text = text.lstrip("\ufeff")
        first = text.splitlines()[0] if text.strip() else ""
        delimiter = ";" if first.count(";") >= first.count(",") else ","
        reader = csv.DictReader(io.StringIO(text), delimiter=delimiter)
        columns = {(c or "").strip().lower() for c in reader.fieldnames or []}
        if missing := [c for c in REQUIRED_COLUMNS if c not in columns]:
            raise GoodsReceiptError(f"goods receipts are missing column(s): {', '.join(missing)}")
        return cls.from_rows(reader)

    @classmethod
    def load(cls, path: str | Path) -> GoodsReceiptRegister:
        return cls.from_csv(Path(path).read_text(encoding="utf-8"))

    def to_csv(self, delimiter: str = ";") -> str:
        buf = io.StringIO()
        writer = csv.writer(buf, delimiter=delimiter, lineterminator="\n")
        writer.writerow(COLUMNS)
        for ln in self.lines:
            quantity = format(ln.quantity.normalize(), "f")
            writer.writerow([ln.po_number, ln.description, quantity, ln.received_on])
        return buf.getvalue()
