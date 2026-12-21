"""Measure the safety net: which extraction errors end up in the review queue?

    invoice-agent eval-review                    # the fixed 30-invoice eval set
    invoice-agent eval-review --held-out 200     # other invoices than the checks were tuned on
    invoice-agent eval-review --suppliers        # also check against a supplier register
    invoice-agent eval-review --min-detection 0.9 --max-false-alarms 0

Field accuracy says how often an extractor is right. This says what happens
when it is wrong: every invoice starts as a correct extraction, gets one known
error (see ``faults``), and goes through the same validation and confidence
scoring as production. No extractor or API key is involved.

- **detection rate**: share of injected errors whose invoice was flagged
- **false alarms**: share of untouched, correct invoices that were flagged anyway

With ``register=True`` the invoices are also compared with a supplier register
built from the correct invoices (every supplier and account known), which is
what a well-kept ERP supplier master looks like.
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import Any

from .evaluate import EVAL_TODAY
from .faults import DOCUMENT_FAULTS, FAULTS, inject, reprint
from .pdf_text import pdf_to_text
from .pipeline import ExtractionResult
from .review import field_confidence, low_confidence
from .schema import Invoice
from .suppliers import SupplierRegister, register_issues
from .synth import (
    SyntheticInvoice,
    eval_set,
    make_hard_invoice,
    make_invoice,
    render_pdf,
    supplier_register,
)
from .validation import validate_invoice

HELD_OUT_START = 1000
"""First seed of the held-out invoices; the eval set uses seeds 1-30."""


def held_out(count: int) -> list[SyntheticInvoice]:
    """``count`` invoices outside the eval set, alternating clean and hard."""
    seeds = range(HELD_OUT_START, HELD_OUT_START + count)
    return [make_hard_invoice(s) if s % 2 else make_invoice(s) for s in seeds]


def flagged_fields(
    invoice: Invoice, text: str, register: SupplierRegister | None = None
) -> list[str]:
    issues = validate_invoice(invoice, today=EVAL_TODAY)
    if register is not None:
        issues += register_issues(invoice, register)
    result = ExtractionResult(invoice, issues, "injected")
    return low_confidence(field_confidence(result, text))


def run_review_eval(
    items: list[SyntheticInvoice] | None = None, register: bool = False
) -> dict[str, Any]:
    items = items if items is not None else eval_set()
    master = supplier_register(items) if register else None
    counts = {name: {"injected": 0, "flagged": 0} for name in FAULTS}
    missed: dict[str, list[str]] = {name: [] for name in FAULTS}
    false_alarms: dict[str, list[str]] = {}
    with tempfile.TemporaryDirectory() as tmp:
        for seed, item in enumerate(items):
            text = pdf_to_text(render_pdf(item, Path(tmp) / f"{item.id}.pdf")).text
            if fields := flagged_fields(item.invoice, text, master):
                false_alarms[item.id] = fields
            for name in FAULTS:
                broken = inject(name, item.invoice, seed)
                if broken is None:
                    continue
                counts[name]["injected"] += 1
                page = reprint(text, item.invoice, broken) if name in DOCUMENT_FAULTS else text
                if flagged_fields(broken, page, master):
                    counts[name]["flagged"] += 1
                else:
                    missed[name].append(item.id)
    injected = sum(c["injected"] for c in counts.values())
    flagged = sum(c["flagged"] for c in counts.values())
    return {
        "invoices": len(items),
        "supplier_register": register,
        "injected": injected,
        "flagged": flagged,
        "detection_rate": flagged / injected if injected else 0.0,
        "false_alarm_rate": len(false_alarms) / len(items) if items else 0.0,
        "false_alarms": false_alarms,
        "by_fault": {name: {**c, "missed": missed[name]} for name, c in counts.items()},
    }


def to_markdown(report: dict[str, Any]) -> str:
    lines = [
        "### Review queue: injected extraction errors"
        + (" (with supplier register)" if report.get("supplier_register") else ""),
        "",
        "| injected error | injected | flagged | detection |",
        "|---|---|---|---|",
    ]
    for name, row in report["by_fault"].items():
        rate = f"{row['flagged'] / row['injected'] * 100:.1f}%" if row["injected"] else "n/a"
        lines.append(f"| {name} | {row['injected']} | {row['flagged']} | {rate} |")
    lines += [
        f"| **all** | {report['injected']} | {report['flagged']} "
        f"| **{report['detection_rate'] * 100:.1f}%** |",
        "",
        f"False alarms: {len(report['false_alarms'])} of {report['invoices']} correct invoices "
        f"({report['false_alarm_rate'] * 100:.1f}%)",
    ]
    return "\n".join(lines) + "\n"


def write_report(report: dict[str, Any], out_dir: str | Path) -> tuple[Path, Path]:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    name = "eval-review-suppliers" if report.get("supplier_register") else "eval-review"
    json_path, md_path = out / f"{name}.json", out / f"{name}.md"
    json_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    md_path.write_text(to_markdown(report), encoding="utf-8")
    return json_path, md_path
