"""Field-level metrics against ground truth.

- **Scalar fields** (supplier name and VAT id, buyer name, invoice number,
  dates, currency, reference, IBAN): exact match after whitespace/case
  normalisation. A field that is absent in the truth must also be absent in the
  prediction (inventing a due date is wrong).
- **Money fields** (subtotal, VAT total, total): numeric match within a tolerance
  (default 0.01).
- **Line items**: greedy one-to-one matching on description + net amount, then
  precision, recall and F1.

A failed extraction (``pred is None``) scores every field as wrong and F1 0.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from .schema import Invoice, LineItem

TEXT_FIELDS = (
    "supplier.name",
    "supplier.vat_id",
    "buyer.name",
    "invoice_number",
    "issue_date",
    "due_date",
    "currency",
    "payment_reference",
    "iban",
)
MONEY_FIELDS = ("subtotal", "vat_total", "total")
FIELDS = TEXT_FIELDS + MONEY_FIELDS
TOLERANCE = Decimal("0.01")


def _get(invoice: Invoice, path: str) -> Any:
    obj: Any = invoice
    for part in path.split("."):
        if obj is None:
            return None
        obj = getattr(obj, part, None)
    return obj


def _norm(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, str):
        return " ".join(value.split()).casefold()
    return value


def _line_match(pred: LineItem, truth: LineItem, tolerance: Decimal) -> bool:
    return _norm(pred.description) == _norm(truth.description) and (
        abs(pred.amount - truth.amount) <= tolerance
    )


def line_item_prf(
    pred: list[LineItem], truth: list[LineItem], tolerance: Decimal = TOLERANCE
) -> tuple[float, float, float]:
    unmatched = list(truth)
    hits = 0
    for line in pred:
        for i, candidate in enumerate(unmatched):
            if _line_match(line, candidate, tolerance):
                hits += 1
                del unmatched[i]
                break
    precision = hits / len(pred) if pred else 0.0
    recall = hits / len(truth) if truth else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return precision, recall, f1


@dataclass
class InvoiceScore:
    id: str
    extracted: bool
    fields: dict[str, bool] = field(default_factory=dict)
    line_precision: float = 0.0
    line_recall: float = 0.0
    line_f1: float = 0.0

    @property
    def field_accuracy(self) -> float:
        return sum(self.fields.values()) / len(self.fields) if self.fields else 0.0

    @property
    def exact(self) -> bool:
        return self.extracted and all(self.fields.values()) and self.line_f1 == 1.0


def score_invoice(
    id: str, pred: Invoice | None, truth: Invoice, tolerance: Decimal = TOLERANCE
) -> InvoiceScore:
    if pred is None:
        return InvoiceScore(id, False, {name: False for name in FIELDS})
    fields: dict[str, bool] = {}
    for name in TEXT_FIELDS:
        fields[name] = _norm(_get(pred, name)) == _norm(_get(truth, name))
    for name in MONEY_FIELDS:
        fields[name] = abs(_get(pred, name) - _get(truth, name)) <= tolerance
    p, r, f1 = line_item_prf(pred.line_items, truth.line_items, tolerance)
    return InvoiceScore(id, True, fields, p, r, f1)


def summarize(scores: list[InvoiceScore]) -> dict[str, Any]:
    """Aggregate metrics over a list of per-invoice scores."""
    n = len(scores)
    if not n:
        return {"invoices": 0}
    return {
        "invoices": n,
        "extraction_rate": sum(s.extracted for s in scores) / n,
        "exact_match_rate": sum(s.exact for s in scores) / n,
        "field_accuracy": sum(s.field_accuracy for s in scores) / n,
        "line_item_f1": sum(s.line_f1 for s in scores) / n,
        "per_field": {name: sum(s.fields[name] for s in scores) / n for name in FIELDS},
    }
