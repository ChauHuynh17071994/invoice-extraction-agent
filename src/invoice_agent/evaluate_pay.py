"""Measure the payment proposal end to end: PDF in, payment decision out.

    invoice-agent eval-pay                    # the fixed 30-invoice eval set
    invoice-agent eval-pay --held-out 200     # other invoices
    invoice-agent eval-pay --max-wrong 0 --min-agreement 0.8

Every invoice gets its supplier's payment terms (``with_payment_terms``), is
rendered to PDF, read back with the offline regex baseline and triaged like
``extract`` does. Invoices that go to the review queue are not paid by the run.
The proposal built from what was read is compared with the proposal built from
the ground truth, line by line (decision, payment date, amount, account), for
several payment runs per invoice: soon after issue, on the last day of the
discount, a few days before the due date and after it.

Each case ends in one of three outcomes:

- **same**: the run pays (or defers, or holds) exactly what the truth says
- **review**: the invoice went to the review queue; the payment waits for a person,
  nothing wrong is paid
- **wrong**: a different amount, date, account or decision. Money paid wrongly is
  the one outcome a payment run must never have, so CI gates it at zero.

*Payment hazards* add the situations a run must hold instead of paying: the same
invoice twice in one run, an invoice already in the payment ledger, an account
that is not in the supplier register, a credit note as large as the invoice;
and one it must pay: a partial credit note netted against its invoice.
"""

from __future__ import annotations

import dataclasses
import json
import tempfile
from collections.abc import Callable
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from .evaluate import EVAL_TODAY
from .evaluate_po import rebill
from .extractors import ExtractionError, RegexExtractor
from .payments import DEFAULT_HORIZON_DAYS, PaymentLedger, ProposalLine, build_proposal
from .pdf_text import pdf_to_text
from .pipeline import run_extraction
from .review import low_confidence, triage
from .schema import Invoice
from .suppliers import Supplier, SupplierRegister
from .synth import (
    SyntheticInvoice,
    eval_set,
    make_credit_note,
    render_pdf,
    supplier_register,
    with_payment_terms,
)

Doc = tuple[str, Invoice]


def run_dates(invoice: Invoice) -> dict[str, date]:
    """The payment runs each invoice is checked in."""
    issue = invoice.issue_date
    runs = {"after issue": issue + timedelta(days=2)}
    if invoice.cash_discount:
        runs["last discount day"] = issue + timedelta(days=invoice.cash_discount.days)
    if invoice.due_date:
        runs["before due"] = invoice.due_date - timedelta(days=3)
        runs["overdue"] = invoice.due_date + timedelta(days=5)
    return runs


def _read(item: SyntheticInvoice, folder: Path) -> Invoice | None:
    """The invoice as an approved record, or None (unreadable or sent to review)."""
    text = pdf_to_text(render_pdf(item, folder / f"{item.id}.pdf")).text
    try:
        result = run_extraction(RegexExtractor(), text, today=EVAL_TODAY)
    except ExtractionError:
        return None
    scores, _ = triage(item.id, result, text)
    return None if low_confidence(scores) else result.invoice


def _key(line: ProposalLine) -> tuple:
    return (line.decision, line.pay_date, line.amount, line.invoice.iban)


def compare(
    truth: list[Doc], read: list[Doc | None], run: date, **context: Any
) -> tuple[str, list[ProposalLine]]:
    """``same``, ``review`` or ``wrong`` for one run, and the proposal from what was read."""
    expected = build_proposal(truth, run, DEFAULT_HORIZON_DAYS, **context)
    if any(doc is None for doc in read):
        return "review", []
    got = build_proposal([d for d in read if d], run, DEFAULT_HORIZON_DAYS, **context)
    want = {line.source: _key(line) for line in expected.lines}
    have = {line.source: _key(line) for line in got.lines}
    return ("same" if want == have else "wrong"), got.lines


def _credit(item: SyntheticInvoice, partial: bool) -> SyntheticInvoice | None:
    """A credit note from the same supplier (clean items only: same seed, same layout)."""
    if item.variant != "clean":
        return None
    note = make_credit_note(int(item.id.split("-")[1]))
    inv = note.invoice
    if partial:
        if len(inv.line_items) < 2:
            return None
        inv = rebill(inv, inv.line_items[:1])
    return dataclasses.replace(note, invoice=inv)


Hazard = Callable[[SyntheticInvoice, Invoice, Invoice | None, Path], dict[str, Any] | None]


def _resent(item, truth, read, folder):
    again = ("resent", read[1]) if read else None
    return {"truth": [(item.id, truth), ("resent", truth)], "read": [read, again]}


def _already_paid(item, truth, read, folder):
    ledger = PaymentLedger()
    ledger.record(ProposalLine("last week", truth, "pay", "", truth.issue_date))
    return {"truth": [(item.id, truth)], "read": [read], "ledger": ledger}


def _account_not_on_file(item, truth, read, folder):
    register = supplier_register([item])
    [known] = register.suppliers
    changed = Supplier(
        known.supplier_id, known.name, known.vat_id, frozenset({"FI2112345600000785"})
    )
    return {"truth": [(item.id, truth)], "read": [read], "register": SupplierRegister([changed])}


def _credit_case(partial: bool) -> Hazard:
    def hazard(item, truth, read, folder):
        note = _credit(item, partial)
        if note is None:
            return None
        note_read = _read(note, folder)
        return {
            "truth": [(item.id, truth), (note.id, note.invoice)],
            "read": [read, (note.id, note_read) if note_read is not None else None],
        }

    return hazard


SHOULD_HOLD: dict[str, Hazard] = {
    "same invoice twice in one run": _resent,
    "already in the payment ledger": _already_paid,
    "account not in the supplier register": _account_not_on_file,
    "credit note as large as the invoice": _credit_case(partial=False),
}
SHOULD_PAY: dict[str, Hazard] = {"partial credit note netted": _credit_case(partial=True)}


def _due_run(truth: Invoice) -> date | None:
    """A run in which the invoice would be paid, for the hazards."""
    runs = run_dates(truth)
    return runs.get("last discount day") or runs.get("before due")


def run_pay_eval(items: list[SyntheticInvoice] | None = None) -> dict[str, Any]:
    items = with_payment_terms(items if items is not None else eval_set())
    outcomes = {"same": 0, "review": 0, "wrong": 0}
    by_run: dict[str, dict[str, int]] = {}
    wrong_cases: list[str] = []
    hazards = {
        name: {"applied": 0, "same": 0, "review": 0, "wrong": 0, "cases": []}
        for name in SHOULD_HOLD | SHOULD_PAY
    }
    discount_offered = discount_taken = 0
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        for item in items:
            truth = item.invoice
            read = _read(item, folder)
            pair = (item.id, read) if read is not None else None
            for run_name, run in run_dates(truth).items():
                outcome, lines = compare([(item.id, truth)], [pair], run)
                outcomes[outcome] += 1
                row = by_run.setdefault(run_name, {"same": 0, "review": 0, "wrong": 0})
                row[outcome] += 1
                if outcome == "wrong":
                    wrong_cases.append(f"{item.id} @ {run_name}")
                if run_name == "last discount day":
                    discount_offered += 1
                    discount_taken += any(line.discount > 0 for line in lines)
            run = _due_run(truth)
            if run is None:
                continue
            for name, hazard in (SHOULD_HOLD | SHOULD_PAY).items():
                case = hazard(item, truth, pair, folder)
                if case is None:
                    continue
                truth_docs, read_docs = case.pop("truth"), case.pop("read")
                outcome, lines = compare(truth_docs, read_docs, run, **case)
                row = hazards[name]
                row["applied"] += 1
                row[outcome] += 1
                if outcome == "wrong":
                    row["cases"].append(item.id)
    cases = sum(outcomes.values())
    decided = outcomes["same"] + outcomes["wrong"]
    return {
        "invoices": len(items),
        "with_discount": sum(1 for it in items if it.invoice.cash_discount),
        "horizon_days": DEFAULT_HORIZON_DAYS,
        "cases": cases,
        **outcomes,
        "agreement": outcomes["same"] / cases if cases else 0.0,
        "wrong_rate": outcomes["wrong"] / decided if decided else 0.0,
        "wrong_cases": wrong_cases,
        "discount_runs": discount_offered,
        "discount_taken": discount_taken,
        "by_run": by_run,
        "hazards": {
            name: {**row, "expected": "hold" if name in SHOULD_HOLD else "pay"}
            for name, row in hazards.items()
        },
    }


def to_markdown(report: dict[str, Any]) -> str:
    lines = [
        "### Payment proposal: from PDF against the ground truth",
        "",
        "| payment run | same | review | wrong |",
        "|---|---|---|---|",
    ]
    for name, row in report["by_run"].items():
        lines.append(f"| {name} | {row['same']} | {row['review']} | {row['wrong']} |")
    lines += [
        "",
        "| hazard | expected | applied | same as truth | review | wrong |",
        "|---|---|---|---|---|---|",
    ]
    for name, row in report["hazards"].items():
        lines.append(
            f"| {name} | {row['expected']} | {row['applied']} | {row['same']} | "
            f"{row['review']} | {row['wrong']} |"
        )
    lines += [
        "",
        f"{report['same']} of {report['cases']} invoice runs match the truth "
        f"({report['agreement'] * 100:.1f}%), {report['review']} wait in the review queue, "
        f"{report['wrong']} would pay something else. Early-payment discount taken in "
        f"{report['discount_taken']} of {report['discount_runs']} runs on its last day "
        f"({report['with_discount']} of {report['invoices']} invoices offer one).",
    ]
    return "\n".join(lines) + "\n"


def write_report(report: dict[str, Any], out_dir: str | Path) -> tuple[Path, Path]:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    json_path, md_path = out / "eval-pay.json", out / "eval-pay.md"
    json_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    md_path.write_text(to_markdown(report), encoding="utf-8")
    return json_path, md_path
