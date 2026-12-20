"""Find invoices that would be posted (and paid) twice.

Suppliers resend invoices, and the same PDF often arrives by e-mail and by
post. Two invoices are the same when supplier and invoice number match after
normalisation, so ``INV-2026-0042`` equals ``inv 2026 0042``. Amounts are not
part of the key: the same number with another amount is even more suspicious.
"""

from __future__ import annotations

import re

from .schema import Invoice

Key = tuple[str, str]


def invoice_key(invoice: Invoice) -> Key:
    supplier = invoice.supplier.vat_id or " ".join(invoice.supplier.name.casefold().split())
    number = re.sub(r"[\W_]+", "", invoice.invoice_number).upper()
    # A number made only of punctuation would normalise to nothing and match every other one.
    return supplier, number or invoice.invoice_number


class DuplicateFilter:
    """Remembers where each invoice was first seen."""

    def __init__(self) -> None:
        self._seen: dict[Key, str] = {}

    def check(self, invoice: Invoice, source: str) -> str | None:
        """Source of the earlier copy, or ``None`` (and remember this one) when it is new."""
        key = invoice_key(invoice)
        first = self._seen.get(key)
        if first is None:
            self._seen[key] = source
        return first
