from datetime import date, timedelta
from decimal import Decimal

import pytest

from invoice_agent.synth import make_invoice
from invoice_agent.validation import errors, identifier_issues, validate_invoice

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


def test_valid_identifiers_raise_nothing():
    inv = make_invoice(5).invoice
    assert identifier_issues(inv) == []


def test_misread_iban_digit_is_an_error():
    inv = make_invoice(5).invoice
    digits = list(inv.iban)
    digits[-1] = "0" if digits[-1] != "0" else "1"
    issues = validate_invoice(_changed(iban="".join(digits)), today=TODAY)
    assert [i.field for i in errors(issues)] == ["iban"]


def test_wrong_finnish_vat_id_and_reference_check_digits():
    inv = make_invoice(5).invoice
    supplier = inv.supplier.model_copy(update={"vat_id": "FI07375463"})
    ref = inv.payment_reference
    bad_ref = ref[:-1] + str((int(ref[-1]) + 1) % 10)
    issues = identifier_issues(
        inv.model_copy(update={"supplier": supplier, "payment_reference": bad_ref})
    )
    assert {i.field for i in issues} == {"supplier.vat_id", "payment_reference"}


def test_foreign_ids_and_free_text_references_are_not_checked():
    inv = make_invoice(5).invoice
    supplier = inv.supplier.model_copy(update={"vat_id": "SE556677889901"})
    other = inv.model_copy(update={"supplier": supplier, "payment_reference": "PO-4471/B"})
    assert identifier_issues(other) == []


def test_rf_reference_is_checked():
    inv = make_invoice(5).invoice
    assert identifier_issues(inv.model_copy(update={"payment_reference": "RF18539007547034"})) == []
    bad = inv.model_copy(update={"payment_reference": "RF19539007547034"})
    assert [i.field for i in identifier_issues(bad)] == ["payment_reference"]


def test_invoice_number_equal_to_the_reference_is_a_warning_not_an_error():
    inv = make_invoice(2).invoice
    inv = inv.model_copy(update={"invoice_number": inv.payment_reference})
    issues = validate_invoice(inv, today=date(2026, 12, 31))
    assert [(i.field, i.severity) for i in issues] == [("invoice_number", "warning")]
    assert errors(issues) == []


def _credit(seed=5):
    inv = make_invoice(seed).invoice
    lines = [
        line.model_copy(update={"unit_price": -line.unit_price, "amount": -line.amount})
        for line in inv.line_items
    ]
    return inv.model_copy(
        update={
            "document_type": "credit_note",
            "line_items": lines,
            "subtotal": -inv.subtotal,
            "vat_total": -inv.vat_total,
            "total": -inv.total,
        }
    )


def test_credit_note_with_negative_amounts_is_valid():
    assert validate_invoice(_credit(), today=TODAY) == []


def test_sign_must_match_the_document_type():
    as_invoice = _credit().model_copy(update={"document_type": "invoice"})
    assert {i.field for i in validate_invoice(as_invoice, today=TODAY)} == {"vat_total", "total"}
    as_credit = _changed(document_type="credit_note")
    assert {i.field for i in validate_invoice(as_credit, today=TODAY)} == {"vat_total", "total"}


def test_discount_period_after_the_due_date_is_a_warning():
    from invoice_agent.schema import CashDiscount

    inv = make_invoice(5).invoice
    days = (inv.due_date - inv.issue_date).days
    ok = inv.model_copy(update={"cash_discount": CashDiscount(percent=Decimal(2), days=days)})
    assert validate_invoice(ok, today=TODAY) == []
    late = inv.model_copy(update={"cash_discount": CashDiscount(percent=Decimal(2), days=days + 1)})
    issues = validate_invoice(late, today=TODAY)
    assert [(i.field, i.severity) for i in issues] == [("cash_discount.days", "warning")]
    assert errors(issues) == []
