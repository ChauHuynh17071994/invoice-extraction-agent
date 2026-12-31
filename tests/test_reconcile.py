from datetime import date
from decimal import Decimal

from invoice_agent.camt import Statement, StatementEntry
from invoice_agent.reconcile import reconcile
from invoice_agent.sepa import SentTransfer

DAY = date(2026, 3, 10)
IBAN = "FI3715903000000103"


def _sent(e2e, amount="100.00", reference="RF18539007547034"):
    return SentTransfer(e2e, DAY, "Mänty Retail Oy", IBAN, Decimal(amount), "EUR", reference)


def _debit(ref, e2e, amount="100.00", **kw):
    return StatementEntry(ref, DAY, "debit", Decimal(amount), "EUR", end_to_end=e2e, **kw)


def _stmt(*entries):
    return [Statement("S1", "FI2112345600000785", tuple(entries))]


def _statuses(result):
    return [
        (line.status, line.transfer.end_to_end if line.transfer else None) for line in result.lines
    ]


def test_matching_debit_clears_the_transfer():
    result = reconcile([_sent("A")], _stmt(_debit("E1", "A")))
    assert _statuses(result) == [("cleared", "A")]
    assert result.summary()["cleared_total"] == "100.00"
    assert result.open_items == []


def test_return_beats_the_booked_debit():
    back = StatementEntry(
        "E2", DAY, "credit", Decimal("100.00"), "EUR", end_to_end="A", return_reason="AC04"
    )
    result = reconcile([_sent("A")], _stmt(_debit("E1", "A"), back))
    [line] = result.lines
    assert line.status == "returned" and line.reason == "AC04: closed account"
    assert [t.end_to_end for t in result.returned] == ["A"]


def test_other_amount_twice_booked_and_missing():
    result = reconcile(
        [_sent("A"), _sent("B"), _sent("C")],
        _stmt(_debit("E1", "A", "99.50"), _debit("E2", "B"), _debit("E3", "B")),
    )
    assert _statuses(result) == [
        ("amount differs", "A"),
        ("booked twice", "B"),
        ("not booked", "C"),
    ]
    assert result.lines[0].reason == "booked 99.50 EUR, sent 100.00 EUR (-0.50)"
    assert result.lines[1].reason == "entries E2, E3"


def test_pending_entries_do_not_count_as_booked():
    pending = _debit("E1", "A", status="PDNG")
    assert _statuses(reconcile([_sent("A")], _stmt(pending))) == [("not booked", "A")]


def test_debit_without_end_to_end_id_matches_on_account_and_amount():
    plain = _debit("E1", None, iban=IBAN, reference="RF18539007547034")
    [line] = reconcile([_sent("A")], _stmt(plain)).lines
    assert line.status == "cleared" and "account, amount and reference" in line.reason
    other_ref = _debit("E1", None, iban=IBAN, reference="RF000")
    result = reconcile([_sent("A")], _stmt(other_ref))
    assert sorted(line.status for line in result.lines) == ["not booked", "unknown debit"]


def test_unknown_debits_are_listed_and_incoming_credits_counted():
    salary = StatementEntry("E9", DAY, "credit", Decimal("500"), "EUR")
    result = reconcile([], _stmt(_debit("E1", "ZZZ"), salary))
    [line] = result.lines
    assert line.status == "unknown debit" and line.reason == "EndToEndId ZZZ"
    summary = result.summary()
    assert (summary["unknown debit"], summary["incoming_ignored"], summary["transfers"]) == (
        1,
        1,
        0,
    )


def test_csv_has_one_row_per_line():
    result = reconcile([_sent("A"), _sent("B")], _stmt(_debit("E1", "A")))
    rows = result.to_csv().splitlines()
    assert rows[0].startswith("status;end_to_end;pay_date")
    assert rows[1].startswith(
        "cleared;A;2026-03-10;Mänty Retail Oy;FI3715903000000103;100.00;100.00"
    )
    assert rows[2].startswith("not booked;B;")
