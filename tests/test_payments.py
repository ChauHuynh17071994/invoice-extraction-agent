from datetime import date, timedelta
from decimal import Decimal

import pytest

from invoice_agent.payments import (
    build_proposal,
    discount_amount,
    discount_date,
    plan_invoice,
)
from invoice_agent.schema import CashDiscount
from invoice_agent.synth import make_invoice

ISSUE = date(2026, 3, 2)


def _inv(seed=5, net=30, discount=None, **update):
    inv = make_invoice(seed).invoice
    cd = CashDiscount(percent=Decimal(discount[0]), days=discount[1]) if discount else None
    return inv.model_copy(
        update={
            "issue_date": ISSUE,
            "due_date": ISSUE + timedelta(days=net) if net is not None else None,
            "cash_discount": cd,
            **update,
        }
    )


def test_discount_is_on_the_gross_total_rounded_half_up():
    inv = _inv(discount=("2", 10), total=Decimal("100.25"))
    assert discount_amount(inv) == Decimal("2.01")  # 2.005 -> 2.01
    assert discount_date(inv) == ISSUE + timedelta(days=10)
    assert discount_amount(_inv()) == 0 and discount_date(_inv()) is None


def test_open_discount_is_paid_on_its_last_day():
    inv = _inv(discount=("2", 10))
    line = plan_invoice(inv, run_date=ISSUE + timedelta(days=5))
    assert line.decision == "pay"
    assert line.pay_date == ISSUE + timedelta(days=10)
    assert line.discount == discount_amount(inv) > 0
    assert line.amount == inv.total - line.discount


def test_discount_beyond_the_horizon_is_deferred_and_a_missed_one_falls_back_to_due():
    inv = _inv(discount=("2", 10))
    assert plan_invoice(inv, run_date=ISSUE, horizon_days=3).decision == "defer"
    late = plan_invoice(inv, run_date=ISSUE + timedelta(days=11))
    assert late.decision == "defer" and late.reason == f"not due until {inv.due_date}"
    on_due = plan_invoice(inv, run_date=ISSUE + timedelta(days=25))
    assert (on_due.decision, on_due.pay_date, on_due.discount) == ("pay", inv.due_date, 0)


@pytest.mark.parametrize(
    ("run_offset", "decision", "reason"),
    [
        (0, "defer", "not due until"),
        (24, "pay", "due "),
        (30, "pay", "due "),
        (35, "pay", "overdue since"),
    ],
)
def test_due_date_decisions(run_offset, decision, reason):
    inv = _inv(net=30)
    run = ISSUE + timedelta(days=run_offset)
    line = plan_invoice(inv, run_date=run)
    assert line.decision == decision and line.reason.startswith(reason)
    if decision == "pay":
        assert line.pay_date == max(run, inv.due_date)
        assert line.amount == inv.total


def test_held_without_due_date_or_in_another_currency():
    assert plan_invoice(_inv(net=None), ISSUE).reason == "no due date"
    held = plan_invoice(_inv(currency="SEK"), ISSUE + timedelta(days=30))
    assert held.decision == "hold" and "EUR only" in held.reason
    assert held.amount == 0


def test_proposal_totals_sorting_and_csv():
    a, b, c = _inv(1, net=14), _inv(2, discount=("2", 10)), _inv(3, net=None)
    run = ISSUE + timedelta(days=8)
    proposal = build_proposal([("a.pdf", a), ("b.pdf", b), ("c.pdf", c)], run)
    assert [line.source for line in proposal.lines] == ["b.pdf", "a.pdf", "c.pdf"]
    assert proposal.total == a.total + b.total - discount_amount(b)
    assert proposal.summary() == {
        "run_date": run.isoformat(),
        "pay": 2,
        "defer": 0,
        "hold": 1,
        "total": f"{proposal.total:.2f}",
        "discounts_taken": f"{discount_amount(b):.2f}",
    }
    rows = proposal.to_csv().splitlines()
    assert rows[0].startswith("source;supplier;invoice_no")
    assert rows[1].split(";")[4:6] == ["pay", (ISSUE + timedelta(days=10)).isoformat()]
    assert len(rows) == 4


RUN = ISSUE + timedelta(days=28)  # invoices with net 30 are due within the week


def _credit(inv, amount):
    from invoice_agent.synth import make_credit_note

    cn = make_credit_note(5).invoice
    return cn.model_copy(
        update={
            "supplier": inv.supplier,
            "issue_date": ISSUE,
            "total": -Decimal(amount),
            "iban": None,
        }
    )


def test_credit_note_is_netted_on_the_earliest_payment_date():
    from invoice_agent.payments import build_proposal

    a = _inv(5, net=30)
    b = a.model_copy(update={"invoice_number": "INV-B", "due_date": ISSUE + timedelta(days=32)})
    cn = _credit(a, "10.00")
    proposal = build_proposal([("a", a), ("b", b), ("cn", cn)], RUN)
    paid = {line.source: line for line in proposal.to_pay}
    assert set(paid) == {"a", "b", "cn"}
    assert {line.pay_date for line in paid.values()} == {a.due_date}
    assert paid["cn"].amount == Decimal("-10.00")
    assert paid["cn"].reason == f"offsets {a.invoice_number}, INV-B"
    assert proposal.total == a.total + b.total - 10


def test_credit_larger_than_the_invoices_holds_the_supplier_and_lone_credit_waits():
    from invoice_agent.payments import build_proposal

    a = _inv(5, net=30)
    proposal = build_proposal([("a", a), ("cn", _credit(a, a.total + 1))], RUN)
    assert {line.decision for line in proposal.lines} == {"hold"}
    assert "credit notes exceed the invoices (net -1.00)" in proposal.lines[0].reason
    alone = build_proposal([("cn", _credit(a, "5.00"))], RUN)
    assert alone.lines[0].decision == "defer"
    assert alone.total == 0


def test_bad_or_unregistered_accounts_are_held():
    from invoice_agent.payments import build_proposal
    from invoice_agent.suppliers import Supplier, SupplierRegister, normalise_iban

    a = _inv(5, net=30)
    for iban, reason in ((None, "no IBAN"), ("FI0012345600000785", "is not valid")):
        line = build_proposal([("a", a.model_copy(update={"iban": iban}))], RUN).lines[0]
        assert line.decision == "hold" and reason in line.reason
    known = Supplier(
        "S-1001", a.supplier.name, a.supplier.vat_id, frozenset({normalise_iban(a.iban)})
    )
    other = Supplier(
        "S-1001", a.supplier.name, a.supplier.vat_id, frozenset({"FI2112345600000785"})
    )
    assert (
        build_proposal([("a", a)], RUN, register=SupplierRegister([known])).lines[0].decision
        == "pay"
    )
    held = build_proposal([("a", a)], RUN, register=SupplierRegister([other])).lines[0]
    assert held.reason == f"IBAN {a.iban} is not on file for S-1001"
    missing = build_proposal([("a", a)], RUN, register=SupplierRegister([])).lines[0]
    assert missing.reason == "supplier not in the register"


def test_duplicates_and_ledger_prevent_paying_twice(tmp_path):
    from invoice_agent.payments import PaymentLedger, build_proposal

    a = _inv(5, net=30)
    resent = a.model_copy(update={"invoice_number": a.invoice_number.lower()})
    first = build_proposal([("a.pdf", a), ("again.pdf", resent)], RUN)
    assert [line.decision for line in first.lines] == ["pay", "hold"]
    assert first.lines[1].reason == "duplicate of a.pdf"

    ledger = PaymentLedger(tmp_path / "paid.jsonl")
    for line in first.to_pay:
        ledger.record(line)
    ledger.save()
    later = build_proposal([("a2.pdf", a)], RUN, ledger=PaymentLedger(tmp_path / "paid.jsonl"))
    assert later.lines[0].decision == "hold"
    assert later.lines[0].reason == f"already paid on {a.due_date} (a.pdf)"


def test_a_returned_transfer_is_released_and_paid_again(tmp_path):
    from invoice_agent.payments import PaymentLedger, build_proposal

    a, b = _inv(5, net=30), _inv(6, net=30)
    path = tmp_path / "paid.jsonl"
    ledger = PaymentLedger(path)
    first = build_proposal([("a.pdf", a), ("b.pdf", b)], RUN)
    for n, line in enumerate(first.to_pay):
        ledger.record(line, f"E2E-{n}")
    ledger.save()

    ledger = PaymentLedger(path)
    released = ledger.release("E2E-0", "AC04: closed account")
    assert [row["source"] for row in released] == [first.to_pay[0].source]
    assert ledger.release("E2E-0", "again") == []  # nothing left to release
    ledger.save()
    rows = path.read_text().splitlines()
    assert len(rows) == 3 and '"released": "AC04: closed account"' in rows[-1]

    again = build_proposal([("a.pdf", a), ("b.pdf", b)], RUN, ledger=PaymentLedger(path))
    decisions = {line.source: line.decision for line in again.lines}
    assert decisions[first.to_pay[0].source] == "pay"
    assert decisions[first.to_pay[1].source] == "hold"


def test_release_keeps_a_later_payment_under_another_id(tmp_path):
    from invoice_agent.payments import PaymentLedger, build_proposal

    a = _inv(5, net=30)
    [line] = build_proposal([("a.pdf", a)], RUN).to_pay
    ledger = PaymentLedger(tmp_path / "paid.jsonl")
    ledger.record(line, "OLD")
    ledger.release("OLD", "AC01")
    ledger.record(line, "NEW")
    ledger.save()
    reloaded = PaymentLedger(tmp_path / "paid.jsonl")
    assert reloaded.release("OLD", "late return") == []
    assert reloaded.paid(a)["end_to_end"] == "NEW"
