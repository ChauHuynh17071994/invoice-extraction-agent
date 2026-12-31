"""A pretend bank: books a pain.001 file onto a camt.053 statement, with seeded hazards.

Real banks are not available offline, so reconciliation is tested and measured
against this simulator. By default every transfer is booked as requested on its
execution date. A hazard per EndToEndId changes what the statement shows:

- ``return``: booked, then booked back two days later with a return reason code
- ``short``: booked for a different amount (a bank fee or a manual change)
- ``missing``: not on the statement at all
- ``pending``: on the statement with status ``PDNG`` (not booked yet)
- ``twice``: booked twice
- ``no-id``: booked without the EndToEndId, the way some banks report batch items

``extra_debits`` adds debits the payment run never asked for.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Literal

from .camt import Statement, StatementEntry, write_camt053
from .sepa import SentTransfer

Hazard = Literal["return", "short", "missing", "pending", "twice", "no-id"]
HAZARDS: tuple[Hazard, ...] = ("return", "short", "missing", "pending", "twice", "no-id")
RETURN_DELAY = timedelta(days=2)
SHORT_BY = Decimal("-2.50")
"""Amount difference of a ``short`` booking: a fee taken from the transfer."""


@dataclass(frozen=True)
class ExtraDebit:
    amount: Decimal
    booking_date: date
    counterparty: str
    iban: str | None = None
    end_to_end: str | None = None


def simulate_statement(
    sent: list[SentTransfer],
    account_iban: str,
    hazards: dict[str, Hazard] | None = None,
    extra_debits: list[ExtraDebit] | None = None,
    statement_id: str = "SIM-STMT",
    return_reason: str = "AC04",
) -> Statement:
    """The statement a bank would send after executing ``sent``."""
    hazards = hazards or {}
    unknown = set(hazards) - {t.end_to_end for t in sent}
    if unknown:
        raise ValueError(f"hazards for transfers not in the file: {sorted(unknown)}")
    entries: list[StatementEntry] = []

    def add(**kw: object) -> None:
        entries.append(StatementEntry(f"SIM{len(entries) + 1:05d}", **kw))

    for t in sent:
        hazard = hazards.get(t.end_to_end)
        if hazard == "missing":
            continue
        debit = {
            "booking_date": t.pay_date,
            "direction": "debit",
            "amount": t.amount + (SHORT_BY if hazard == "short" else 0),
            "currency": t.currency,
            "status": "PDNG" if hazard == "pending" else "BOOK",
            "end_to_end": None if hazard == "no-id" else t.end_to_end,
            "counterparty": t.creditor,
            "iban": t.iban,
            "reference": t.reference,
        }
        add(**debit)
        if hazard == "twice":
            add(**debit)
        if hazard == "return":
            add(
                booking_date=t.pay_date + RETURN_DELAY,
                direction="credit",
                amount=t.amount,
                currency=t.currency,
                end_to_end=t.end_to_end,
                counterparty=t.creditor,
                iban=t.iban,
                return_reason=return_reason,
            )
    for extra in extra_debits or []:
        add(
            booking_date=extra.booking_date,
            direction="debit",
            amount=extra.amount,
            currency="EUR",
            end_to_end=extra.end_to_end,
            counterparty=extra.counterparty,
            iban=extra.iban,
        )
    entries.sort(key=lambda e: (e.booking_date or date.min, e.entry_ref))
    return Statement(statement_id, account_iban, tuple(entries))


def statement_xml(statement: Statement, created: datetime | None = None) -> bytes:
    created = created or datetime.now().replace(microsecond=0)
    return write_camt053(statement, f"MSG-{statement.statement_id}", created.isoformat())
