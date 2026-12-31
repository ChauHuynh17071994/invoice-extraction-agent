from datetime import date, datetime
from decimal import Decimal

import pytest

from invoice_agent.bank_sim import ExtraDebit, simulate_statement, statement_xml
from invoice_agent.camt import read_camt053
from invoice_agent.reconcile import reconcile
from invoice_agent.sepa import SentTransfer

DAY = date(2026, 3, 10)
ACCOUNT = "FI2112345600000785"


def _sent(n):
    return SentTransfer(
        f"E2E-{n}",
        DAY,
        "Mänty Retail Oy",
        "FI3715903000000103",
        Decimal(100 + n),
        "EUR",
        "RF18539007547034" if n % 2 else None,
        None if n % 2 else f"INV-{n}",
    )


def _round_trip(statement):
    [back] = read_camt053(statement_xml(statement, datetime(2026, 3, 13, 6, 0)))
    return back


def test_without_hazards_everything_clears_after_a_round_trip():
    sent = [_sent(n) for n in range(4)]
    stmt = _round_trip(simulate_statement(sent, ACCOUNT))
    assert stmt.iban == ACCOUNT and len(stmt.entries) == 4
    result = reconcile(sent, [stmt])
    assert result.summary()["cleared"] == 4 and result.open_items == []


def test_each_hazard_reconciles_to_its_status():
    sent = [_sent(n) for n in range(7)]
    hazards = {
        "E2E-0": "return",
        "E2E-1": "short",
        "E2E-2": "missing",
        "E2E-3": "pending",
        "E2E-4": "twice",
        "E2E-5": "no-id",
    }
    extra = [ExtraDebit(Decimal("49.90"), DAY, "Unknown Payee", "FI4950009420028730")]
    stmt = _round_trip(simulate_statement(sent, ACCOUNT, hazards, extra))
    result = reconcile(sent, [stmt])
    got = {line.transfer.end_to_end: line.status for line in result.lines if line.transfer}
    assert got == {
        "E2E-0": "returned",
        "E2E-1": "amount differs",
        "E2E-2": "not booked",
        "E2E-3": "not booked",
        "E2E-4": "booked twice",
        "E2E-5": "cleared",
        "E2E-6": "cleared",
    }
    [unknown] = result.by_status("unknown debit")
    assert (
        unknown.entry.amount == Decimal("49.90") and unknown.entry.counterparty == "Unknown Payee"
    )
    returned = next(e for e in stmt.entries if e.is_return)
    assert returned.booking_date == date(2026, 3, 12) and returned.return_reason == "AC04"


def test_hazard_for_an_unknown_transfer_is_an_error():
    with pytest.raises(ValueError, match="not in the file"):
        simulate_statement([_sent(1)], ACCOUNT, {"nope": "return"})
