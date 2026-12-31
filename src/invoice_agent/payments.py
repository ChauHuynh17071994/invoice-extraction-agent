"""Payment proposal: which approved invoices to pay in this payment run, when and how much.

Accounts payable runs payments on a schedule (say every Monday). For each run it
needs a proposal a person can check before the bank file is sent:

- an invoice with an early-payment discount (``2 % 10 days, net 30``) is paid on
  the last day of the discount period while that day is still ahead, and the
  discount is taken off the amount payable
- otherwise it is paid on its due date; an overdue invoice is paid on the run date
- an invoice whose payment date falls after the run's horizon is **deferred** to
  a later run
- an invoice that cannot be paid safely is **held** with a reason (no due date,
  a currency SEPA does not carry, a missing or invalid IBAN, an IBAN that is not
  on file in the supplier register, a duplicate in the same batch, already paid
  according to the payment ledger)
- credit notes are netted against the same supplier's invoices in the run: all of
  them are paid together on the earliest payment date, and if the credit is larger
  than what is owed the supplier is held for a person to settle

The discount is computed on the amount payable including VAT and rounded half up
to the cent, the usual Finnish practice for käteisalennus; adjust ``discount_amount``
if your suppliers compute it on the net amount.
"""

from __future__ import annotations

import csv
import io
import json
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Literal

from .duplicates import Key, invoice_key
from .finnish import is_valid_iban
from .schema import Invoice
from .suppliers import SupplierRegister, normalise_iban

Decision = Literal["pay", "defer", "hold"]
CENT = Decimal("0.01")
SEPA_CURRENCY = "EUR"
DEFAULT_HORIZON_DAYS = 7
"""Pay everything due within a week: the gap to the next weekly run."""

CSV_COLUMNS = (
    "source",
    "supplier",
    "invoice_no",
    "document_type",
    "decision",
    "pay_date",
    "total",
    "discount",
    "amount",
    "iban",
    "payment_reference",
    "reason",
)


def discount_amount(invoice: Invoice) -> Decimal:
    """Discount the supplier offers on ``invoice.total`` (0 without a cash discount)."""
    if invoice.cash_discount is None:
        return Decimal(0)
    raw = invoice.total * invoice.cash_discount.percent / 100
    return raw.quantize(CENT, rounding=ROUND_HALF_UP)


def discount_date(invoice: Invoice) -> date | None:
    """Last day the discount can be taken."""
    if invoice.cash_discount is None:
        return None
    return invoice.issue_date + timedelta(days=invoice.cash_discount.days)


@dataclass(frozen=True)
class ProposalLine:
    source: str
    invoice: Invoice
    decision: Decision
    reason: str
    pay_date: date | None = None
    discount: Decimal = Decimal(0)
    """Early-payment discount taken (0 when paid on the due date)."""

    @property
    def amount(self) -> Decimal:
        """What leaves the bank account for this document (0 unless paid)."""
        if self.decision != "pay":
            return Decimal(0)
        return self.invoice.total - self.discount

    def row(self) -> dict[str, str]:
        inv = self.invoice
        return {
            "source": self.source,
            "supplier": inv.supplier.name,
            "invoice_no": inv.invoice_number,
            "document_type": inv.document_type,
            "decision": self.decision,
            "pay_date": self.pay_date.isoformat() if self.pay_date else "",
            "total": f"{inv.total:.2f}",
            "discount": f"{self.discount:.2f}",
            "amount": f"{self.amount:.2f}",
            "iban": inv.iban or "",
            "payment_reference": inv.payment_reference or "",
            "reason": self.reason,
        }


def plan_invoice(
    invoice: Invoice, run_date: date, horizon_days: int = DEFAULT_HORIZON_DAYS, source: str = ""
) -> ProposalLine:
    """Decide one invoice on its own terms (no netting, no master data)."""
    last_day = run_date + timedelta(days=horizon_days)
    if invoice.currency != SEPA_CURRENCY:
        return ProposalLine(source, invoice, "hold", f"{invoice.currency}: SEPA pays EUR only")
    taken = discount_date(invoice)
    if taken is not None and taken >= run_date:
        if taken > last_day:
            return ProposalLine(source, invoice, "defer", f"discount open until {taken}")
        return ProposalLine(
            source,
            invoice,
            "pay",
            f"{invoice.cash_discount.percent.normalize():f} % discount until {taken}",
            pay_date=taken,
            discount=discount_amount(invoice),
        )
    due = invoice.due_date
    if due is None:
        return ProposalLine(source, invoice, "hold", "no due date")
    if due < run_date:
        return ProposalLine(source, invoice, "pay", f"overdue since {due}", pay_date=run_date)
    if due > last_day:
        return ProposalLine(source, invoice, "defer", f"not due until {due}")
    return ProposalLine(source, invoice, "pay", f"due {due}", pay_date=due)


@dataclass
class Proposal:
    run_date: date
    lines: list[ProposalLine] = field(default_factory=list)

    def by_decision(self, decision: Decision) -> list[ProposalLine]:
        return [line for line in self.lines if line.decision == decision]

    @property
    def to_pay(self) -> list[ProposalLine]:
        return self.by_decision("pay")

    @property
    def total(self) -> Decimal:
        return sum((line.amount for line in self.to_pay), Decimal(0))

    @property
    def discounts(self) -> Decimal:
        return sum((line.discount for line in self.to_pay), Decimal(0))

    def summary(self) -> dict[str, object]:
        return {
            "run_date": self.run_date.isoformat(),
            "pay": len(self.to_pay),
            "defer": len(self.by_decision("defer")),
            "hold": len(self.by_decision("hold")),
            "total": f"{self.total:.2f}",
            "discounts_taken": f"{self.discounts:.2f}",
        }

    def to_csv(self, delimiter: str = ";") -> str:
        buf = io.StringIO()
        writer = csv.DictWriter(buf, CSV_COLUMNS, delimiter=delimiter, lineterminator="\n")
        writer.writeheader()
        writer.writerows(line.row() for line in self.lines)
        return buf.getvalue()


class PaymentLedger:
    """JSONL file of invoices already sent to the bank, so a resent invoice is not paid twice.

    One row per paid document: supplier key, normalised invoice number, source,
    payment date, amount and, when written with the bank file, the ``EndToEndId`` of
    the transfer that carried it (reconciliation matches the bank statement on it).
    ``record`` keeps new rows in memory; ``save`` appends them once the
    bank file has been written.
    """

    def __init__(self, path: str | Path | None = None) -> None:
        self.path = Path(path) if path else None
        self._paid: dict[Key, dict[str, str]] = {}
        self._new: list[dict[str, str]] = []
        if self.path and self.path.exists():
            for text in self.path.read_text(encoding="utf-8").splitlines():
                if text.strip():
                    row = json.loads(text)
                    key = (row["supplier"], row["invoice_number"])
                    if row.get("released"):
                        self._paid.pop(key, None)
                    else:
                        self._paid[key] = row

    def paid(self, invoice: Invoice) -> dict[str, str] | None:
        return self._paid.get(invoice_key(invoice))

    def record(self, line: ProposalLine, end_to_end: str = "") -> None:
        supplier, number = invoice_key(line.invoice)
        row = {
            "supplier": supplier,
            "invoice_number": number,
            "source": line.source,
            "pay_date": line.pay_date.isoformat() if line.pay_date else "",
            "amount": f"{line.amount:.2f}",
        }
        if end_to_end:
            row["end_to_end"] = end_to_end
        self._paid[(supplier, number)] = row
        self._new.append(row)

    def release(self, end_to_end: str, reason: str) -> list[dict[str, str]]:
        """Forget the documents paid by transfer ``end_to_end`` (the bank returned it).

        The ledger stays append-only: a ``released`` row is written for each, so the
        history shows the payment and its return, and the next run pays the invoice
        again. A later payment of the same invoice under another EndToEndId is kept.
        """
        released = []
        for key, row in list(self._paid.items()):
            if row.get("end_to_end") == end_to_end:
                del self._paid[key]
                tombstone = {
                    "supplier": key[0],
                    "invoice_number": key[1],
                    "end_to_end": end_to_end,
                    "released": reason,
                }
                self._new.append(tombstone)
                released.append(row)
        return released

    def save(self) -> None:
        if self.path is None or not self._new:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as fh:
            for row in self._new:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        self._new.clear()


_OPEN_CREDIT = "credit note not offset yet"


def _hold(line: ProposalLine, reason: str) -> ProposalLine:
    return ProposalLine(line.source, line.invoice, "hold", reason)


def _account_problem(invoice: Invoice, register: SupplierRegister | None) -> str | None:
    if not invoice.iban:
        return "no IBAN on the invoice"
    if not is_valid_iban(invoice.iban):
        return f"IBAN {invoice.iban} is not valid"
    if register is None:
        return None
    supplier = register.find(invoice.supplier.vat_id, invoice.supplier.name)
    if supplier is None:
        return "supplier not in the register"
    if normalise_iban(invoice.iban) not in supplier.ibans:
        return f"IBAN {invoice.iban} is not on file for {supplier.supplier_id}"
    return None


def _net_credit_notes(lines: list[ProposalLine]) -> list[ProposalLine]:
    """Pay each supplier's credit notes together with its invoices, or hold them all."""
    groups: dict[tuple[str, str], list[int]] = {}
    for i, line in enumerate(lines):
        is_open_credit = line.reason == _OPEN_CREDIT
        if line.decision == "pay" or is_open_credit:
            key = (invoice_key(line.invoice)[0], line.invoice.currency)
            groups.setdefault(key, []).append(i)
    out = list(lines)
    for indexes in groups.values():
        credits = [i for i in indexes if lines[i].reason == _OPEN_CREDIT]
        paying = [i for i in indexes if lines[i].decision == "pay"]
        if not credits:
            continue
        if not paying:
            for i in credits:
                out[i] = ProposalLine(
                    lines[i].source, lines[i].invoice, "defer", "no invoice to offset in this run"
                )
            continue
        net = sum((lines[i].amount for i in paying), Decimal(0)) + sum(
            (lines[i].invoice.total for i in credits), Decimal(0)
        )
        if net <= 0:
            for i in paying + credits:
                out[i] = _hold(lines[i], f"credit notes exceed the invoices (net {net:.2f})")
            continue
        first = min(lines[i].pay_date for i in paying)
        numbers = ", ".join(lines[i].invoice.invoice_number for i in paying)
        for i in paying:
            line = lines[i]
            out[i] = ProposalLine(
                line.source,
                line.invoice,
                "pay",
                f"{line.reason}; paid with credit notes",
                first,
                line.discount,
            )
        for i in credits:
            out[i] = ProposalLine(
                lines[i].source, lines[i].invoice, "pay", f"offsets {numbers}", first
            )
    return out


def build_proposal(
    documents: Iterable[tuple[str, Invoice]],
    run_date: date,
    horizon_days: int = DEFAULT_HORIZON_DAYS,
    register: SupplierRegister | None = None,
    ledger: PaymentLedger | None = None,
) -> Proposal:
    """A proposal for ``(source, invoice)`` pairs that are already approved.

    With ``register`` every payment must go to an account on file; with ``ledger``
    invoices paid by an earlier run are held instead of paid again.
    """
    lines: list[ProposalLine] = []
    seen: dict[Key, str] = {}
    for source, inv in documents:
        if inv.document_type == "credit_note":
            line = ProposalLine(source, inv, "hold", _OPEN_CREDIT)  # decided when netting
        else:
            line = plan_invoice(inv, run_date, horizon_days, source)
        key = invoice_key(inv)
        paid = ledger.paid(inv) if ledger else None
        if paid:
            line = _hold(line, f"already paid on {paid['pay_date']} ({paid['source']})")
        elif key in seen:
            line = _hold(line, f"duplicate of {seen[key]}")
        elif line.decision != "hold" and (problem := _account_problem(inv, register)):
            line = _hold(line, problem)
        seen.setdefault(key, source)
        lines.append(line)
    lines = _net_credit_notes(lines)
    lines.sort(key=lambda line: (line.pay_date or date.max, line.invoice.supplier.name))
    return Proposal(run_date, lines)
