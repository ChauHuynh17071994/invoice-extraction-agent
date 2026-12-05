"""Run an extractor over the eval set and score it against ground truth.

    invoice-agent eval                                   # offline regex baseline
    invoice-agent eval --extractor claude                # needs ANTHROPIC_API_KEY
    invoice-agent eval --min-field-accuracy 0.6          # CI gate

Every invoice goes through the same path as production: render PDF -> pdf_to_text
-> run_extraction (validation + self-correction for Claude) -> metrics. Reports
are written as JSON and as a markdown table, split by clean / hard variant.
"""

from __future__ import annotations

import json
import tempfile
import time
from datetime import date
from pathlib import Path
from typing import Any

from .extractors import ExtractionError, Extractor
from .metrics import FIELDS, score_invoice, summarize
from .pdf_text import pdf_to_text
from .pipeline import MAX_RETRIES, run_extraction
from .review import field_confidence, low_confidence
from .synth import SyntheticInvoice, eval_set, render_pdf

# Synthetic issue dates fall in 2026; validate as of a fixed day so reports are reproducible.
EVAL_TODAY = date(2026, 12, 31)


def run_eval(
    extractor: Extractor,
    items: list[SyntheticInvoice] | None = None,
    max_retries: int = MAX_RETRIES,
) -> dict[str, Any]:
    items = items if items is not None else eval_set()
    rows: list[dict[str, Any]] = []
    scores = []
    started = time.perf_counter()
    with tempfile.TemporaryDirectory() as tmp:
        for item in items:
            text = pdf_to_text(render_pdf(item, Path(tmp) / f"{item.id}.pdf")).text
            row: dict[str, Any] = {"id": item.id, "variant": item.variant}
            t0 = time.perf_counter()
            try:
                result = run_extraction(extractor, text, max_retries, today=EVAL_TODAY)
            except ExtractionError as exc:
                pred, row["error"] = None, str(exc)
            else:
                pred = result.invoice
                row["valid"] = result.ok
                row["attempts"] = result.attempts
                row["needs_review"] = bool(low_confidence(field_confidence(result, text)))
            row["seconds"] = round(time.perf_counter() - t0, 3)
            score = score_invoice(item.id, pred, item.invoice)
            scores.append(score)
            row["field_accuracy"] = round(score.field_accuracy, 4)
            row["line_item_f1"] = round(score.line_f1, 4)
            row["exact"] = score.exact
            row["wrong_fields"] = [name for name, ok in score.fields.items() if not ok]
            rows.append(row)
    by_variant = {}
    for variant in sorted({item.variant for item in items}):
        by_variant[variant] = summarize(
            [s for s, item in zip(scores, items, strict=True) if item.variant == variant]
        )
    report = {
        "extractor": extractor.name,
        "overall": summarize(scores),
        "by_variant": by_variant,
        "flagged_for_review": sum(bool(r.get("needs_review")) for r in rows),
        "seconds": round(time.perf_counter() - started, 2),
        "invoices": rows,
    }
    usage = getattr(extractor, "usage", None)
    if usage:
        report["usage"] = dict(usage)
    return report


def _pct(value: float) -> str:
    return f"{value * 100:.1f}%"


def to_markdown(report: dict[str, Any]) -> str:
    groups = {"all": report["overall"], **report["by_variant"]}
    head = "| metric | " + " | ".join(groups) + " |"
    lines = [
        f"### Eval: `{report['extractor']}`",
        "",
        head,
        "|---" * (len(groups) + 1) + "|",
        "| invoices | " + " | ".join(str(g["invoices"]) for g in groups.values()) + " |",
    ]
    for key in ("extraction_rate", "exact_match_rate", "field_accuracy", "line_item_f1"):
        lines.append(f"| {key} | " + " | ".join(_pct(g[key]) for g in groups.values()) + " |")
    lines += ["", "| field | " + " | ".join(groups) + " |", "|---" * (len(groups) + 1) + "|"]
    for name in FIELDS:
        cells = " | ".join(_pct(g["per_field"][name]) for g in groups.values())
        lines.append(f"| {name} | {cells} |")
    lines.append("")
    lines.append(f"Flagged for review: {report['flagged_for_review']} of {len(report['invoices'])}")
    if "usage" in report:
        u = report["usage"]
        lines.append(
            f"API calls: {u.get('calls', 0)}, input tokens: {u.get('input_tokens', 0)}, "
            f"output tokens: {u.get('output_tokens', 0)}"
        )
    return "\n".join(lines) + "\n"


def write_report(report: dict[str, Any], out_dir: str | Path) -> tuple[Path, Path]:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    slug = report["extractor"].replace(":", "-").replace("/", "-")
    json_path = out / f"eval-{slug}.json"
    md_path = out / f"eval-{slug}.md"
    json_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    md_path.write_text(to_markdown(report), encoding="utf-8")
    return json_path, md_path
