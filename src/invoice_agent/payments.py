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
  a currency SEPA does not carry)

The discount is computed on the amount payable including VAT and rounded half up
to the cent, the usual Finnish practice for käteisalennus; adjust ``discount_amount``
if your suppliers compute it on the net amount.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

from .schema import Invoice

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


def build_proposal(
    documents: Iterable[tuple[str, Invoice]],
    run_date: date,
    horizon_days: int = DEFAULT_HORIZON_DAYS,
) -> Proposal:
    """A proposal for ``(source, invoice)`` pairs that are already approved."""
    lines = [plan_invoice(inv, run_date, horizon_days, source) for source, inv in documents]
    lines.sort(key=lambda line: (line.pay_date or date.max, line.invoice.supplier.name))
    return Proposal(run_date, lines)
