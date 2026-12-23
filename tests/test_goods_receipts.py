from decimal import Decimal

import pytest

from invoice_agent.goods_receipts import GoodsReceiptError, GoodsReceiptRegister

CSV = """\
po_number;description;quantity;received_on
PO-4500012;Torque wrench;6;2026-12-10
po 4500012;torque  WRENCH;4;2026-12-17
PO-4500012;Safety gloves (pair);40;2026-12-10
PO-4500012;Safety gloves (pair);-2,5;2026-12-18
"""


def test_sums_deliveries_and_returns_per_order_line():
    reg = GoodsReceiptRegister.from_csv(CSV)
    assert len(reg) == 4
    assert reg.received("PO4500012", "Torque wrench") == Decimal(10)
    assert reg.received("PO-4500012", "safety gloves (pair)") == Decimal("37.5")
    assert reg.received("PO-4500012", "Hammer") == Decimal(0)
    assert reg.has_order("po-4500012")
    assert not reg.has_order("PO-4500013")
    assert not reg.has_order(None)


def test_more_returned_than_received_counts_as_nothing_received():
    reg = GoodsReceiptRegister.from_csv(
        "po_number;description;quantity\nPO-1;Desk;1\nPO-1;Desk;-3\n"
    )
    assert reg.received("PO-1", "Desk") == Decimal(0)


def test_comma_delimiter_bom_and_no_date_column():
    text = "\ufeffpo_number,description,quantity\nPO-1,Desk,2\n"
    reg = GoodsReceiptRegister.from_csv(text)
    assert reg.received("PO-1", "desk") == Decimal(2)
    assert reg.lines[0].received_on == ""


def test_round_trips_through_csv():
    reg = GoodsReceiptRegister.from_csv(CSV)
    assert GoodsReceiptRegister.from_csv(reg.to_csv()).lines == reg.lines


def test_load_from_file(tmp_path):
    path = tmp_path / "grn.csv"
    path.write_text(CSV, encoding="utf-8")
    assert len(GoodsReceiptRegister.load(path)) == 4


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("po_number;quantity\nPO-1;1\n", "missing column(s): description"),
        ("", "missing column(s): po_number, description, quantity"),
        (CSV + ";Desk;1;\n", "po_number and description are required"),
        (CSV + "PO-1;;1;\n", "po_number and description are required"),
        (CSV + "PO-1;Desk;two;\n", "quantity 'two' is not a number"),
        (CSV + "PO-1;Desk;;\n", "quantity '' is not a number"),
        (CSV + "PO-1;Desk;NaN;\n", "quantity 'NaN' is not a number"),
    ],
)
def test_rejects_unusable_files(text, message):
    with pytest.raises(GoodsReceiptError, match=message.replace("(", r"\(").replace(")", r"\)")):
        GoodsReceiptRegister.from_csv(text)
