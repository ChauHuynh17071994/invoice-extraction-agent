"""Find invoices that would be posted (and paid) twice.

Suppliers resend invoices, and the same PDF often arrives by e-mail and by
post. Two invoices are the same when supplier and invoice number match after
normalisation, so ``INV-2026-0042`` equals ``inv 2026 0042``. Amounts are not
part of the key: the same number with another amount is even more suspicious.

With a ledger file the memory survives between runs, so an invoice exported
last week is recognised when it is resent today.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from .schema import Invoice

Key = tuple[str, str]


def invoice_key(invoice: Invoice) -> Key:
    supplier = invoice.supplier.vat_id or " ".join(invoice.supplier.name.casefold().split())
    number = re.sub(r"[\W_]+", "", invoice.invoice_number).upper()
    # A number made only of punctuation would normalise to nothing and match every other one.
    return supplier, number or invoice.invoice_number


class DuplicateFilter:
    """Remembers where each invoice was first seen, optionally in a JSONL ledger."""

    def __init__(self, ledger: str | Path | None = None) -> None:
        self._ledger = Path(ledger) if ledger else None
        self._seen: dict[Key, str] = {}
        self._new: list[Key] = []
        if self._ledger and self._ledger.exists():
            for line in self._ledger.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    row = json.loads(line)
                    self._seen[(row["supplier"], row["invoice_number"])] = row["source"]

    def check(self, invoice: Invoice, source: str) -> str | None:
        """Source of the earlier copy, or ``None`` (and remember this one) when it is new."""
        key = invoice_key(invoice)
        first = self._seen.get(key)
        if first is None:
            self._seen[key] = source
            self._new.append(key)
        return first

    def save(self) -> None:
        """Append the new invoices to the ledger. Call it only once the export is written,
        so a failed export does not mark its invoices as already posted."""
        if self._ledger is None or not self._new:
            return
        self._ledger.parent.mkdir(parents=True, exist_ok=True)
        with self._ledger.open("a", encoding="utf-8") as fh:
            for supplier, number in self._new:
                row = {
                    "supplier": supplier,
                    "invoice_number": number,
                    "source": self._seen[(supplier, number)],
                }
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        self._new.clear()
