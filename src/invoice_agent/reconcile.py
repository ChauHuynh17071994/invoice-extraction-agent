"""Reconcile a payment run with the bank statement: was each transfer really paid?

Input: the transfers requested in a pain.001 file and the camt.053 statements
that cover their execution dates. Each transfer ends in one status:

- **cleared**: one booked debit with its EndToEndId and the same amount and currency
  (a debit without an EndToEndId is matched on account, amount and creditor reference
  instead, and the reason says so)
- **returned**: the bank booked the money back (a credit with a return reason code
  for that EndToEndId); the invoice is still unpaid and goes into the next run
- **amount differs**: booked, but for another amount or currency
- **booked twice**: two booked debits for one transfer; ask the bank for one back
- **not booked**: no booked debit yet (missing or still pending); check again with
  the next statement before paying again

And each booked debit that matches no transfer is an **unknown debit** to explain.
Incoming payments that are not returns are not part of the payment run and are
counted, not listed.
"""

from __future__ import annotations

import csv
import io
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Literal

from .camt import RETURN_REASONS, Statement, StatementEntry
from .sepa import SentTransfer

Status = Literal[
    "cleared", "returned", "amount differs", "booked twice", "not booked", "unknown debit"
]
STATUSES: tuple[Status, ...] = (
    "cleared",
    "returned",
    "amount differs",
    "booked twice",
    "not booked",
    "unknown debit",
)
SETTLED: frozenset[Status] = frozenset({"cleared"})
"""Statuses that need nobody's attention."""

CSV_COLUMNS = (
    "status",
    "end_to_end",
    "pay_date",
    "creditor",
    "iban",
    "sent",
    "booked",
    "booking_date",
    "entry",
    "reason",
)


@dataclass(frozen=True)
class ReconLine:
    status: Status
    transfer: SentTransfer | None
    entry: StatementEntry | None = None
    reason: str = ""

    def row(self) -> dict[str, str]:
        t, e = self.transfer, self.entry
        booked: date | None = e.booking_date if e else None
        return {
            "status": self.status,
            "end_to_end": (t.end_to_end if t else e.end_to_end if e else "") or "",
            "pay_date": t.pay_date.isoformat() if t else "",
            "creditor": (t.creditor if t else e.counterparty if e else "") or "",
            "iban": (t.iban if t else e.iban if e else "") or "",
            "sent": f"{t.amount:.2f}" if t else "",
            "booked": f"{e.amount:.2f}" if e else "",
            "booking_date": booked.isoformat() if booked else "",
            "entry": e.entry_ref if e else "",
            "reason": self.reason,
        }


@dataclass
class Reconciliation:
    lines: list[ReconLine] = field(default_factory=list)
    incoming: int = 0
    """Booked credits that are not returns (customer payments, interest, ...)."""

    def by_status(self, status: Status) -> list[ReconLine]:
        return [line for line in self.lines if line.status == status]

    @property
    def returned(self) -> list[SentTransfer]:
        return [line.transfer for line in self.by_status("returned") if line.transfer]

    @property
    def open_items(self) -> list[ReconLine]:
        return [line for line in self.lines if line.status not in SETTLED]

    def summary(self) -> dict[str, object]:
        counts = Counter(line.status for line in self.lines)
        cleared = sum(
            (line.transfer.amount for line in self.by_status("cleared") if line.transfer),
            Decimal(0),
        )
        return {
            **{status: counts.get(status, 0) for status in STATUSES},
            "transfers": sum(1 for line in self.lines if line.transfer),
            "cleared_total": f"{cleared:.2f}",
            "incoming_ignored": self.incoming,
        }

    def to_csv(self, delimiter: str = ";") -> str:
        buf = io.StringIO()
        writer = csv.DictWriter(buf, CSV_COLUMNS, delimiter=delimiter, lineterminator="\n")
        writer.writeheader()
        writer.writerows(line.row() for line in self.lines)
        return buf.getvalue()


def _same_money(transfer: SentTransfer, entry: StatementEntry) -> bool:
    return transfer.amount == entry.amount and transfer.currency == entry.currency


def _fallback(transfer: SentTransfer, entry: StatementEntry) -> bool:
    """A debit without an EndToEndId that is plainly this transfer."""
    if entry.iban != transfer.iban or not _same_money(transfer, entry):
        return False
    return transfer.reference is None or entry.reference in (None, transfer.reference)


def reconcile(sent: Iterable[SentTransfer], statements: Iterable[Statement]) -> Reconciliation:
    """Match ``sent`` transfers with the booked entries of ``statements``."""
    transfers = list(sent)
    known = {t.end_to_end for t in transfers}
    debits: dict[str, list[StatementEntry]] = {}
    returns: dict[str, StatementEntry] = {}
    loose: list[StatementEntry] = []
    result = Reconciliation()
    for stmt in statements:
        for entry in stmt.booked:
            if entry.direction == "credit":
                if entry.is_return and entry.end_to_end in known:
                    returns.setdefault(entry.end_to_end, entry)
                else:
                    result.incoming += 1
            elif entry.end_to_end in known:
                debits.setdefault(entry.end_to_end, []).append(entry)
            else:
                loose.append(entry)
    for t in transfers:
        found = debits.get(t.end_to_end, [])
        if not found:
            match = next((e for e in loose if e.end_to_end is None and _fallback(t, e)), None)
            if match is not None:
                loose.remove(match)
                found = [match]
        back = returns.get(t.end_to_end)
        if back is not None:
            code = back.return_reason or ""
            why = RETURN_REASONS.get(code, "reason not listed")
            result.lines.append(ReconLine("returned", t, back, f"{code}: {why}"))
        elif not found:
            result.lines.append(ReconLine("not booked", t, None, "no booked debit yet"))
        elif len(found) > 1:
            refs = ", ".join(e.entry_ref for e in found)
            result.lines.append(ReconLine("booked twice", t, found[0], f"entries {refs}"))
        elif not _same_money(t, found[0]):
            e = found[0]
            diff = e.amount - t.amount
            result.lines.append(
                ReconLine(
                    "amount differs",
                    t,
                    e,
                    f"booked {e.amount:.2f} {e.currency}, sent {t.amount:.2f} {t.currency}"
                    + (f" ({diff:+.2f})" if e.currency == t.currency else ""),
                )
            )
        else:
            how = "" if found[0].end_to_end else "matched on account, amount and reference"
            result.lines.append(ReconLine("cleared", t, found[0], how))
    for entry in loose:
        reason = f"EndToEndId {entry.end_to_end}" if entry.end_to_end else "no EndToEndId"
        result.lines.append(ReconLine("unknown debit", None, entry, reason))
    return result
