"""Confidence flags per field and a human-review queue.

Confidence is a transparent heuristic, not a model probability:

- 1.0  the value is found in the source text (in any common print format) and no
       check failed on it
- 0.5  the value cannot be found in the source text (possible hallucination or
       OCR-style misread), or it is missing although the page suggests it is there
- 0.6  a warning-level check touched the field
- 0.2  an error-level check failed on the field

Invoices with any field below the threshold go to a JSONL review queue that a
person works through; everything else can be posted automatically.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from .extractors import CREDIT_NOTE, parse_date
from .pipeline import ExtractionResult
from .schema import Invoice

REVIEW_THRESHOLD = 0.7
SCALAR_FIELDS = (
    "supplier.name",
    "supplier.vat_id",
    "buyer.name",
    "invoice_number",
    "issue_date",
    "due_date",
    "currency",
    "subtotal",
    "vat_total",
    "total",
    "payment_reference",
    "iban",
    "po_number",
)
_PRINTED_DATE = re.compile(
    r"(?<!\d)(?:\d{4}-\d{2}-\d{2}|\d{1,2}[./]\d{1,2}[./]\d{4}|\d{1,2} [A-Z][a-z]{2} \d{4})(?!\d)"
)
_DATE_FORMATS = ("%Y-%m-%d", "%d.%m.%Y", "%d %b %Y", "%d/%m/%Y")


# Currencies a Finnish company is likely to be invoiced in, besides the EUR default.
_OTHER_CURRENCY = re.compile(r"\b(?:SEK|NOK|DKK|ISK|USD|GBP|CHF|PLN|CZK|HUF|JPY|CNY|CAD|AUD)\b")


def _compact(text: str) -> str:
    return re.sub(r"\s+", "", text).lower()


def _money_forms(value: Decimal) -> set[str]:
    # Unit prices can have more than two decimals (0.125 per sheet).
    decimals = max(2, -value.normalize().as_tuple().exponent)
    classic = f"{value:,.{decimals}f}"
    return {
        classic,
        classic.replace(",", ""),
        classic.replace(",", " ").replace(".", ","),
        classic.replace(",", "").replace(".", ","),
        classic.replace(",", "X").replace(".", ",").replace("X", "."),
    }


def _forms(value: Any) -> set[str]:
    if isinstance(value, Decimal):
        # Credit notes are recorded as negative but often printed without the minus sign.
        return _money_forms(value) | _money_forms(abs(value))
    if isinstance(value, date):
        return {value.strftime(fmt) for fmt in _DATE_FORMATS}
    return {str(value)}


def _whole_token(form: str) -> re.Pattern[str]:
    """Match ``form`` with any spacing inside it, but not as part of a longer token.

    ``99.00`` must not be found inside ``199.00`` or ``99.005``: a dropped leading
    digit is exactly the misread the confidence score should notice. Known limit:
    ``234,50`` still matches inside ``1 234,50``, because a space there may just as
    well separate two table columns; the arithmetic checks have to catch that one.
    """
    chars = [re.escape(c) for c in form if not c.isspace()]
    return re.compile(r"(?<![\w.,])" + r"\s*".join(chars) + r"(?![.,]?\w)", re.IGNORECASE)


def is_grounded(value: Any, text: str) -> bool:
    """True when some printed form of ``value`` appears in ``text`` as a whole token."""
    return any(_compact(form) and _whole_token(form).search(text) for form in _forms(value))


def _has_later_date(issued: date, text: str) -> bool:
    for found in _PRINTED_DATE.findall(text):
        try:
            if parse_date(found) > issued:
                return True
        except ValueError:  # 99.99.2026 and the like
            continue
    return False


def _get(invoice: Invoice, path: str) -> Any:
    obj: Any = invoice
    for part in path.split("."):
        obj = getattr(obj, part, None)
    return obj


def field_confidence(result: ExtractionResult, text: str) -> dict[str, float]:
    inv = result.invoice
    scores: dict[str, float] = {}
    for path in SCALAR_FIELDS:
        value = _get(inv, path)
        if value is None:
            continue
        if path == "currency" and value == "EUR" and not is_grounded(value, text):
            # EUR is the schema default and often not printed, unless another currency is.
            scores[path] = 0.5 if _OTHER_CURRENCY.search(text) else 1.0
            continue
        scores[path] = 1.0 if is_grounded(value, text) else 0.5
    if (inv.document_type == "credit_note") != bool(CREDIT_NOTE.search(text)):
        scores["document_type"] = 0.5  # paying a credit note is the costliest mix-up of all
    if inv.due_date is None and _has_later_date(inv.issue_date, text):
        scores["due_date"] = 0.5  # no due date extracted, yet the page shows a later date
    for i, line in enumerate(inv.line_items):
        grounded = all(
            is_grounded(v, text) for v in (line.description, line.unit_price, line.amount)
        )
        scores[f"line_items.{i}"] = 1.0 if grounded else 0.5
    for issue in result.issues:
        key = issue.field
        if key.startswith("line_items."):
            key = ".".join(key.split(".")[:2])
        penalty = 0.2 if issue.severity == "error" else 0.6
        scores[key] = min(scores.get(key, 1.0), penalty)
    return scores


def low_confidence(scores: dict[str, float], threshold: float = REVIEW_THRESHOLD) -> list[str]:
    return sorted(field for field, score in scores.items() if score < threshold)


@dataclass
class ReviewQueue:
    """Append-only JSONL queue of invoices that need a human look."""

    path: Path

    def __post_init__(self) -> None:
        self.path = Path(self.path)

    def add(self, source: str, result: ExtractionResult, scores: dict[str, float]) -> dict:
        entry = {
            "queued_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "source": source,
            "extractor": result.extractor,
            "attempts": result.attempts,
            "low_confidence": low_confidence(scores),
            "issues": [str(issue) for issue in result.issues],
            "invoice": result.invoice.to_json_dict(),
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
        return entry

    def entries(self) -> list[dict]:
        if not self.path.exists():
            return []
        lines = self.path.read_text(encoding="utf-8").splitlines()
        return [json.loads(line) for line in lines if line.strip()]


def triage(
    source: str,
    result: ExtractionResult,
    text: str,
    queue: ReviewQueue | None = None,
    threshold: float = REVIEW_THRESHOLD,
) -> tuple[dict[str, float], bool]:
    """Score the fields; queue the invoice when any field is below ``threshold``."""
    scores = field_confidence(result, text)
    needs_review = bool(low_confidence(scores, threshold))
    if needs_review and queue is not None:
        queue.add(source, result, scores)
    return scores, needs_review
