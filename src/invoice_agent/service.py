"""Shared by the CLI and the HTTP API: text in, JSON-ready extraction record out."""

from __future__ import annotations

from typing import Any

from .extractors import ExtractionError, Extractor
from .pipeline import MAX_RETRIES, run_extraction
from .review import ReviewQueue, triage


def failed_record(source: str, extractor: Extractor, error: str) -> dict[str, Any]:
    return {"source": source, "extractor": extractor.name, "ok": False, "error": error}


def build_record(
    source: str,
    text: str,
    extractor: Extractor,
    max_retries: int = MAX_RETRIES,
    queue: ReviewQueue | None = None,
) -> dict[str, Any]:
    """Extract, validate, score confidence and (optionally) queue for review."""
    try:
        result = run_extraction(extractor, text, max_retries=max_retries)
    except ExtractionError as exc:
        return failed_record(source, extractor, str(exc))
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
