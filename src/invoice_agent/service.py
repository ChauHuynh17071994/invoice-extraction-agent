"""Shared by the CLI and the HTTP API: text in, JSON-ready extraction record out."""

from __future__ import annotations

from collections import Counter
from typing import Any

from .extractors import ExtractionError, Extractor
from .goods_receipts import GoodsReceiptRegister
from .pipeline import MAX_RETRIES, run_extraction
from .purchase_orders import BilledLedger, PurchaseOrderRegister, po_issues
from .review import ReviewQueue, low_confidence, triage
from .suppliers import SupplierRegister, register_issues


def failed_record(source: str, extractor: Extractor, error: str) -> dict[str, Any]:
    return {"source": source, "extractor": extractor.name, "ok": False, "error": error}


def build_record(
    source: str,
    text: str,
    extractor: Extractor,
    max_retries: int = MAX_RETRIES,
    queue: ReviewQueue | None = None,
    register: SupplierRegister | None = None,
    orders: PurchaseOrderRegister | None = None,
    billed: BilledLedger | None = None,
    receipts: GoodsReceiptRegister | None = None,
) -> dict[str, Any]:
    """Extract, validate, score confidence and (optionally) queue for review.

    With a supplier ``register`` the invoice is also compared with the supplier master
    data after extraction; those issues count like validation issues for the confidence,
    the review queue and ``ok``. The same goes for the purchase order match with ``orders``,
    which counts units already billed on exported invoices when ``billed`` is given and
    becomes a three-way match (billed against received) with goods ``receipts``.
    """
    try:
        result = run_extraction(extractor, text, max_retries=max_retries)
    except ExtractionError as exc:
        return failed_record(source, extractor, str(exc))
    if register is not None:
        result.issues = [*result.issues, *register_issues(result.invoice, register)]
    if orders is not None:
        result.issues = [
            *result.issues,
            *po_issues(result.invoice, orders, ledger=billed, receipts=receipts),
        ]
    scores, needs_review = triage(source, result, text, queue)
    return {
        "source": source,
        "extractor": result.extractor,
        "ok": result.ok,
        "attempts": result.attempts,
        "issues": [str(issue) for issue in result.issues],
        "needs_review": needs_review,
        "confidence": scores,
        "invoice": result.invoice.to_json_dict(),
    }


def summarise(records: list[dict[str, Any]], top: int = 5) -> dict[str, Any]:
    """What a person needs after a folder run: how many went through, and why the rest did not.

    ``review_fields`` counts how often each field was below the review threshold, so a
    supplier layout that keeps losing its due date shows up as one number, not 40 files.
    """
    failed = [r["source"] for r in records if "error" in r]
    review = [r for r in records if "error" not in r and r.get("needs_review")]
    fields = Counter(field for r in review for field in low_confidence(r.get("confidence", {})))
    return {
        "files": len(records),
        "ok": sum(1 for r in records if "error" not in r and not r.get("needs_review")),
        "needs_review": len(review),
        "failed": len(failed),
        "failed_files": failed,
        "review_fields": dict(fields.most_common(top)),
    }
