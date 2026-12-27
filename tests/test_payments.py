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
