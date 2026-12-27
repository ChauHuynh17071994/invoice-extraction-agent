from datetime import date
from decimal import Decimal

import pytest
from pydantic import ValidationError

from invoice_agent.schema import Invoice

VALID = {
    "supplier": {"name": "Pohjola Tools Oy", "vat_id": "fi 1234 5678", "address": "Espoo"},
    "buyer": {"name": "Kide Logistics Ltd"},
    "invoice_number": "INV-2026-0042",
    "issue_date": "2026-11-02",
    "due_date": "2026-11-16",
    "currency": "eur",
    "line_items": [
        {
            "description": "Torque wrench",
            "quantity": "2",
            "unit_price": "45.50",
            "vat_rate": "25.5",
            "amount": "91.00",
        }
    ],
    "subtotal": "91.00",
    "vat_total": "23.21",
    "total": "114.21",
    "iban": "FI21 1234 5600 0007 85",
}


def test_valid_invoice_is_parsed_and_normalised():
    inv = Invoice.model_validate(VALID)
    assert inv.supplier.vat_id == "FI12345678"
    assert inv.currency == "EUR"
    assert inv.issue_date == date(2026, 11, 2)
    assert inv.line_items[0].amount == Decimal("91.00")
    assert inv.iban == "FI2112345600000785"


def test_json_dict_keeps_money_exact():
    data = Invoice.model_validate(VALID).to_json_dict()
    assert data["total"] == "114.21"
    assert data["issue_date"] == "2026-11-02"


@pytest.mark.parametrize(
    "patch",
    [
        {"currency": "EURO"},
        {"line_items": []},
        {"invoice_number": ""},
        {"document_type": "receipt"},
        {"unexpected": "field"},
        {"issue_date": "02/11/2026"},
    ],
)
def test_invalid_invoices_are_rejected(patch):
    with pytest.raises(ValidationError):
        Invoice.model_validate({**VALID, **patch})


def test_line_item_needs_positive_quantity():
    line = {**VALID["line_items"][0], "quantity": "0"}
    with pytest.raises(ValidationError):
        Invoice.model_validate({**VALID, "line_items": [line]})


def test_po_number_is_optional_and_whitespace_is_collapsed():
    assert Invoice.model_validate(VALID).po_number is None
    inv = Invoice.model_validate({**VALID, "po_number": "  PO  4500012345 "})
    assert inv.po_number == "PO 4500012345"
    assert Invoice.model_validate({**VALID, "po_number": "   "}).po_number is None


def test_cash_discount_is_optional_and_bounded():
    from invoice_agent.schema import CashDiscount

    assert Invoice.model_validate(VALID).cash_discount is None
    inv = Invoice.model_validate(VALID | {"cash_discount": {"percent": "2", "days": 10}})
    assert inv.cash_discount == CashDiscount(percent=Decimal("2"), days=10)
    assert inv.to_json_dict()["cash_discount"] == {"percent": "2", "days": 10}
    for bad in (
        {"percent": "0", "days": 10},
        {"percent": "25", "days": 10},
        {"percent": "2", "days": 0},
    ):
        with pytest.raises(ValidationError):
            Invoice.model_validate(VALID | {"cash_discount": bad})
