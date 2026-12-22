from decimal import Decimal

import pytest

from invoice_agent.purchase_orders import (
    PurchaseOrderError,
    PurchaseOrderRegister,
    normalise_po,
)

CSV = """\
po_number;supplier_vat_id;currency;description;quantity;unit_price
PO-4500012;FI 0737 5462;eur;Torque wrench;10;45.50
PO-4500012;FI07375462;EUR;Safety gloves (pair);40;6,90
PO-4500013;SE556677889901;SEK;Consulting, hour;8;950.00
"""


def test_loads_order_lines_grouped_by_po():
    reg = PurchaseOrderRegister.from_csv(CSV)
    assert len(reg) == 2
    order = reg.get("po 4500012")
    assert order is not None
    assert order.supplier_vat_id == "FI07375462"
    assert order.currency == "EUR"
    assert [ln.quantity for ln in order.lines] == [Decimal(10), Decimal(40)]
    assert order.lines[1].unit_price == Decimal("6.90")
    assert order.line_for("  safety  GLOVES (pair)") is order.lines[1]
    assert order.line_for("Hammer") is None


def test_unknown_or_missing_po_is_none():
    reg = PurchaseOrderRegister.from_csv(CSV)
    assert reg.get("PO-9999") is None
    assert reg.get(None) is None
    assert reg.get("  ") is None


def test_comma_delimiter_bom_and_default_currency():
    text = "\ufeffpo_number,supplier_vat_id,description,quantity,unit_price\nPO-1,FI1,Desk,1,100\n"
    assert PurchaseOrderRegister.from_csv(text).get("PO-1").currency == "EUR"


def test_round_trips_through_csv():
    reg = PurchaseOrderRegister.from_csv(CSV)
    again = PurchaseOrderRegister.from_csv(reg.to_csv())
    assert again.orders == reg.orders


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("po_number;description;quantity\nPO-1;Desk;1\n", "supplier_vat_id, unit_price"),
        (CSV + ";FI1;EUR;Desk;1;10\n", "po_number and description are required"),
        (CSV + "PO-1;FI1;EUR;Desk;one;10\n", "quantity 'one' is not a number"),
        (CSV + "PO-1;FI1;EUR;Desk;0;10\n", "quantity must be positive"),
        (CSV + "PO-4500013;SE556677889901;EUR;Desk;1;10\n", "another supplier or currency"),
    ],
)
def test_rejects_unusable_files(text, message):
    with pytest.raises(PurchaseOrderError, match=message.replace("(", r"\(")):
        PurchaseOrderRegister.from_csv(text)


def test_normalise_po():
    assert normalise_po(" po 45 00012 ") == normalise_po("PO-4500012") == "PO4500012"
    assert normalise_po(None) == ""
