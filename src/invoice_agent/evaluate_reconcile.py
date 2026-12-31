"""Measure bank reconciliation end to end: PDF in, payment run, bank statement, ledger.

    invoice-agent eval-reconcile                  # the fixed 30-invoice eval set
    invoice-agent eval-reconcile --held-out 200   # other invoices
    invoice-agent eval-reconcile --max-false-clears 0 --min-accuracy 1.0

The invoices (with their suppliers' payment terms) are rendered to PDF, read
back with the offline regex baseline and triaged; the approved ones are paid in
runs of ten (``pay`` with a payment ledger, the pain.001 file read back). The
bank simulator books each run several times with different seeded hazards per
transfer (returned, booked short, missing, pending, booked twice, booked without
the EndToEndId, or nothing) plus one debit nobody sent, and ``reconcile``
classifies every transfer and statement line.

Measured:

- **accuracy**: transfers whose status is the one the hazard implies
- **false clears**: a transfer reported ``cleared`` that was returned, booked for
  another amount, booked twice or not booked. It is the error that leaves an
  invoice unpaid while the books say paid, so CI gates it at zero.
- **unknown debits found**: debits nobody sent that are listed for a person
- **ledger**: after releasing returns, the next run pays exactly the returned
  invoices again and holds every other one

The simulator is part of this repository, so this checks the matching and ledger
logic, not a real bank's camt dialect; run one real statement through
``reconcile`` before relying on it.
"""

from __future__ import annotations

import json
import random
import tempfile
from collections import Counter
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from .bank_sim import HAZARDS, ExtraDebit, Hazard, simulate_statement
from .evaluate_pay import _read
from .payments import PaymentLedger, build_proposal
from .reconcile import reconcile
from .schema import Invoice
from .sepa import Debtor, build_pain001, read_pain001, transfers
from .synth import SyntheticInvoice, eval_set, with_payment_terms

DEBTOR = Debtor("Kide Logistics Ltd", "FI2112345600000785")
RUN_SIZE = 10
SCENARIOS = 5
"""Statements per payment run, each with its own hazards."""
HAZARD_SHARE = 0.5
EXPECTED = {
    None: "cleared",
    "no-id": "cleared",
    "return": "returned",
    "short": "amount differs",
    "missing": "not booked",
    "pending": "not booked",
    "twice": "booked twice",
}


def _runs(docs: list[tuple[str, Invoice]]) -> list[list[tuple[str, Invoice]]]:
    return [docs[i : i + RUN_SIZE] for i in range(0, len(docs), RUN_SIZE)]


def run_reconcile_eval(
    items: list[SyntheticInvoice] | None = None, seed: int = 7
) -> dict[str, Any]:
    items = with_payment_terms(items if items is not None else eval_set())
    rng = random.Random(seed)
    names = ["none", *HAZARDS]
    per_hazard = {name: {"applied": 0, "correct": 0} for name in names}
    confusion: Counter[str] = Counter()
    false_clears: list[str] = []
    extra_found = extra_total = 0
    ledger_ok = ledger_total = 0
    paid_docs = transfers_total = 0
    read_back = 0
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        docs = []
        for item in items:
            invoice = _read(item, folder)
            if invoice is not None:
                docs.append((item.id, invoice))
        read_back = len(docs)
        for r, run_docs in enumerate(_runs(docs)):
            run_date = max(inv.due_date or inv.issue_date for _, inv in run_docs) + timedelta(1)
            proposal = build_proposal(run_docs, run_date)
            if not proposal.to_pay:
                continue
            items_sent = transfers(proposal)
            pain = build_pain001(proposal, DEBTOR, f"EVAL-{r:03d}")
            sent = read_pain001(pain)
            paid_docs += sum(len(t.lines) for t in items_sent)
            transfers_total += len(sent)
            for s in range(SCENARIOS):
                hazards: dict[str, Hazard] = {
                    t.end_to_end: rng.choice(HAZARDS) for t in sent if rng.random() < HAZARD_SHARE
                }
                stranger = ExtraDebit(Decimal("49.90"), run_date, "Unknown payee")
                stmt = simulate_statement(sent, DEBTOR.iban, hazards, [stranger], f"S{r}-{s}")
                result = reconcile(sent, [stmt])
                status = {
                    line.transfer.end_to_end: line.status for line in result.lines if line.transfer
                }
                for t in sent:
                    hazard = hazards.get(t.end_to_end)
                    want, got = EXPECTED[hazard], status[t.end_to_end]
                    row = per_hazard[hazard or "none"]
                    row["applied"] += 1
                    row["correct"] += want == got
                    confusion[f"{want} -> {got}"] += 1
                    if got == "cleared" and want != "cleared":
                        false_clears.append(f"run {r} scenario {s}: {t.end_to_end} ({hazard})")
                extra_total += 1
                extra_found += any(
                    line.entry is not None and line.entry.counterparty == "Unknown payee"
                    for line in result.by_status("unknown debit")
                )
                # ledger: pay, release the returns, and the next run pays only those again
                ledger = PaymentLedger(folder / f"paid-{r}-{s}.jsonl")
                for transfer in items_sent:
                    for line in transfer.lines:
                        ledger.record(line, transfer.end_to_end)
                ledger.save()
                for line in result.by_status("returned"):
                    ledger.release(line.transfer.end_to_end, line.reason)
                ledger.save()
                returned = {
                    pay_line.source
                    for transfer in items_sent
                    if hazards.get(transfer.end_to_end) == "return"
                    for pay_line in transfer.lines
                }
                again = build_proposal(run_docs, run_date, ledger=PaymentLedger(ledger.path))
                for line in again.lines:
                    if line.source not in {p.source for p in proposal.to_pay}:
                        continue
                    ledger_total += 1
                    ledger_ok += (line.decision == "pay") == (line.source in returned)
    checked = sum(row["applied"] for row in per_hazard.values())
    correct = sum(row["correct"] for row in per_hazard.values())
    return {
        "invoices": len(items),
        "approved": read_back,
        "paid_documents": paid_docs,
        "transfers": transfers_total,
        "scenarios_per_run": SCENARIOS,
        "checked": checked,
        "correct": correct,
        "accuracy": correct / checked if checked else 0.0,
        "false_clears": len(false_clears),
        "false_clear_cases": false_clears,
        "unknown_debits": extra_total,
        "unknown_debits_found": extra_found,
        "ledger_checked": ledger_total,
        "ledger_correct": ledger_ok,
        "by_hazard": per_hazard,
        "confusion": dict(sorted(confusion.items())),
    }


def to_markdown(report: dict[str, Any]) -> str:
    lines = [
        "### Bank reconciliation: payment runs booked by the bank simulator",
        "",
        "| hazard | expected status | transfers | correct |",
        "|---|---|---|---|",
    ]
    for name, row in report["by_hazard"].items():
        want = EXPECTED[None if name == "none" else name]
        lines.append(f"| {name} | {want} | {row['applied']} | {row['correct']} |")
    lines += [
        "",
        f"{report['correct']} of {report['checked']} transfer outcomes classified correctly "
        f"({report['accuracy'] * 100:.1f}%), {report['false_clears']} false clears; "
        f"{report['unknown_debits_found']} of {report['unknown_debits']} unknown debits listed; "
        f"ledger right for {report['ledger_correct']} of {report['ledger_checked']} documents "
        f"in the next run. {report['approved']} of {report['invoices']} invoices approved from "
        f"PDF, {report['paid_documents']} documents paid in {report['transfers']} transfers, "
        f"each run booked {report['scenarios_per_run']} times.",
    ]
    return "\n".join(lines) + "\n"


def write_report(report: dict[str, Any], out_dir: str | Path) -> tuple[Path, Path]:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    json_path, md_path = out / "eval-reconcile.json", out / "eval-reconcile.md"
    json_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    md_path.write_text(to_markdown(report), encoding="utf-8")
    return json_path, md_path
