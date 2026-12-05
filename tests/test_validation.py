from datetime import date, timedelta
from decimal import Decimal

import pytest

from invoice_agent.synth import make_invoice
from invoice_agent.validation import errors, validate_invoice

TODAY = date(2026, 12, 31)


def _changed(seed=5, **update):
    return make_invoice(seed).invoice.model_copy(update=update)


@pytest.mark.parametrize("seed", range(1, 31))
def test_generated_invoices_are_consistent(seed):
    assert validate_invoice(make_invoice(seed).invoice, today=TODAY) == []


def test_wrong_line_amount_is_reported_with_its_index():
    inv = make_invoice(5).invoice
    lines = [line.model_copy() for line in inv.line_items]
    lines[0] = lines[0].model_copy(update={"amount": lines[0].amount + 10})
    issues = validate_invoice(inv.model_copy(update={"line_items": lines}), today=TODAY)
    fields = [i.field for i in issues]
    assert "line_items.0.amount" in fields
    assert "subtotal" in fields  # the line sum no longer matches either


def test_total_mismatch():
    inv = make_invoice(5).invoice
    issues = validate_invoice(_changed(total=inv.total + Decimal("1.00")), today=TODAY)
    assert [i.field for i in issues] == ["total"]
    assert "but total is" in issues[0].message


def test_vat_total_mismatch():
    inv = make_invoice(5).invoice
    issues = validate_invoice(_changed(vat_total=inv.vat_total + 5), today=TODAY)
    assert {i.field for i in issues} == {"vat_total", "total"}


def test_rounding_within_a_cent_per_line_is_accepted():
    inv = make_invoice(5).invoice
    issues = validate_invoice(
        _changed(vat_total=inv.vat_total + Decimal("0.01"), total=inv.total + Decimal("0.01")),
        today=TODAY,
    )
    assert issues == []


def test_date_checks():
    inv = make_invoice(5).invoice
    early_due = _changed(due_date=inv.issue_date - timedelta(days=1))
    assert [i.field for i in validate_invoice(early_due, today=TODAY)] == ["due_date"]

    future = _changed(issue_date=TODAY + timedelta(days=1), due_date=None)
    assert [i.field for i in validate_invoice(future, today=TODAY)] == ["issue_date"]

    old = _changed(issue_date=date(2019, 1, 1), due_date=None)
    issues = validate_invoice(old, today=TODAY)
    assert issues[0].severity == "warning"
    assert errors(issues) == []
