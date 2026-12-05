"""Extraction pipeline: extract, validate and, for Claude, self-correct.

The self-correction loop keeps one conversation going. When the forced
``record_invoice`` call fails schema validation or the cross-field checks, the
problems go back to the model as an ``is_error`` tool result and it is asked
to call the tool again. At most ``max_retries`` extra calls are made; after
that the best attempt is returned with its remaining issues, so nothing is
silently accepted.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Any

from pydantic import ValidationError

from .claude_extractor import ClaudeExtractor
from .extractors import ExtractionError, Extractor
from .schema import Invoice
from .validation import Issue, errors, validate_invoice

MAX_RETRIES = 2


@dataclass
class ExtractionResult:
    invoice: Invoice
    issues: list[Issue]
    extractor: str
    attempts: int = 1
    feedback: list[list[str]] = field(default_factory=list)
    """The error lists sent back to the model, one per retry."""

    @property
    def ok(self) -> bool:
        return not errors(self.issues)


def _schema_feedback(exc: ValidationError) -> list[str]:
    return [
        f"{'.'.join(str(p) for p in err['loc']) or '<root>'}: {err['msg']}" for err in exc.errors()
    ]


def _retry_turns(call_content: list[Any], call_id: str, problems: list[str]) -> list[dict]:
    body = (
        "The recorded invoice failed validation:\n"
        + "\n".join(f"- {p}" for p in problems)
        + "\nRe-read the invoice text and call record_invoice again with corrected values. "
        "Fix only what the invoice actually shows; do not force numbers to add up."
    )
    return [
        {"role": "assistant", "content": call_content},
        {
            "role": "user",
            "content": [
                {"type": "tool_result", "tool_use_id": call_id, "is_error": True, "content": body}
            ],
        },
    ]


def extract_with_correction(
    extractor: ClaudeExtractor,
    text: str,
    max_retries: int = MAX_RETRIES,
    today: date | None = None,
) -> ExtractionResult:
    messages: list[dict[str, Any]] = [extractor.first_message(text)]
    feedback: list[list[str]] = []
    best: ExtractionResult | None = None
    last_partial: dict[str, Any] = {}
    for attempt in range(1, max_retries + 2):
        call = extractor.request(messages)
        try:
            invoice = Invoice.model_validate(call.input)
        except ValidationError as exc:
            problems = _schema_feedback(exc)
            last_partial = call.input
        else:
            issues = validate_invoice(invoice, today=today)
            result = ExtractionResult(invoice, issues, extractor.name, attempt, list(feedback))
            if result.ok:
                return result
            if best is None or len(errors(issues)) <= len(errors(best.issues)):
                best = result
            problems = [str(issue) for issue in errors(issues)]
        if attempt == max_retries + 1:
            break
        feedback.append(problems)
        messages += _retry_turns(call.content, call.id, problems)
    if best is None:
        raise ExtractionError(
            f"{extractor.name}: no schema-valid invoice after {max_retries + 1} attempts",
            last_partial,
        )
    best.attempts = max_retries + 1
    best.feedback = feedback
    return best


def run_extraction(
    extractor: Extractor,
    text: str,
    max_retries: int = MAX_RETRIES,
    today: date | None = None,
) -> ExtractionResult:
    """Extract and validate with any extractor; Claude gets the self-correction loop."""
    if isinstance(extractor, ClaudeExtractor):
        return extract_with_correction(extractor, text, max_retries=max_retries, today=today)
    invoice = extractor.extract(text)
    return ExtractionResult(invoice, validate_invoice(invoice, today=today), extractor.name)
