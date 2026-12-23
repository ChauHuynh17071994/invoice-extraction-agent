from decimal import Decimal

import pytest

from invoice_agent.goods_receipts import GoodsReceiptRegister
from invoice_agent.purchase_orders import (
    BilledLedger,
    PurchaseOrderError,
    PurchaseOrderRegister,
    normalise_po,
    po_issues,
)
from invoice_agent.schema import Invoice
from invoice_agent.validation import Issue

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


# --- matching -------------------------------------------------------------


def _invoice(**update) -> Invoice:
    lines = update.pop(
        "lines",
        [("Torque wrench", "10", "45.50"), ("Safety gloves (pair)", "40", "6.90")],
    )
    items = [
        {
            "description": d,
            "quantity": q,
            "unit_price": p,
            "vat_rate": "25.5",
            "amount": str(Decimal(q) * Decimal(p)),
        }
        for d, q, p in lines
    ]
    subtotal = sum(Decimal(i["amount"]) for i in items)
    data = {
        "supplier": {"name": "Pohjola Tools Oy", "vat_id": "FI07375462"},
        "invoice_number": "INV-1",
        "issue_date": "2026-11-02",
        "line_items": items,
        "subtotal": str(subtotal),
        "vat_total": "0",
        "total": str(subtotal),
        "po_number": "PO-4500012",
    }
    return Invoice.model_validate(data | update)


REG = PurchaseOrderRegister.from_csv(CSV)


def _found(invoice: Invoice) -> list[tuple[str, str]]:
    return [(i.field, i.severity) for i in po_issues(invoice, REG)]


def test_invoice_that_matches_its_order_has_no_issues():
    assert po_issues(_invoice(), REG) == []
    assert po_issues(_invoice(lines=[("Torque wrench", "4", "45.50")]), REG) == []  # partial


def test_missing_or_unknown_po_is_a_warning():
    assert _found(_invoice(po_number=None)) == [("po_number", "warning")]
    assert _found(_invoice(po_number="PO-999")) == [("po_number", "warning")]


def test_po_of_another_supplier_or_currency_is_an_error():
    other = {"name": "Nordbyte Consulting AB", "vat_id": "SE556677889901"}
    assert _found(_invoice(supplier=other)) == [("po_number", "error")]
    assert _found(_invoice(currency="SEK")) == [("currency", "error")]


def test_price_above_the_order_is_an_error_within_tolerance_is_not():
    assert _found(_invoice(lines=[("Torque wrench", "10", "47.00")])) == [
        ("line_items.0.unit_price", "error")
    ]
    assert _found(_invoice(lines=[("Torque wrench", "10", "45.70")])) == []  # +0.44 %
    assert _found(_invoice(lines=[("Torque wrench", "10", "39.00")])) == []  # cheaper is fine


def test_quantity_above_the_order_is_counted_over_all_lines():
    assert _found(_invoice(lines=[("Torque wrench", "12", "45.50")])) == [
        ("line_items.0.quantity", "error")
    ]
    split = [("Torque wrench", "6", "45.50"), ("torque  wrench", "6", "45.50")]
    assert _found(_invoice(lines=split)) == [("line_items.1.quantity", "error")]


def test_line_not_on_the_order_is_a_warning():
    lines = [("Torque wrench", "10", "45.50"), ("Express delivery", "1", "25.00")]
    assert _found(_invoice(lines=lines)) == [("line_items.1", "warning")]


def test_credit_note_is_only_matched_on_po_supplier_and_currency():
    credit = _invoice(
        document_type="credit_note",
        lines=[("Torque wrench", "50", "-45.50")],
    )
    assert po_issues(credit, REG) == []


# --- billed across invoices -------------------------------------------------


def test_second_invoice_for_the_full_quantity_is_caught_with_a_ledger(tmp_path):
    path = tmp_path / "billed.jsonl"
    first = BilledLedger(path)
    first.record(_invoice(), "inv-1.pdf")
    first.save()

    ledger = BilledLedger(path)  # next run
    assert ledger.billed("po 4500012", "TORQUE WRENCH") == 10
    again = po_issues(_invoice(invoice_number="INV-2"), REG, ledger=ledger)
    assert [(i.field, i.severity) for i in again] == [
        ("line_items.0.quantity", "error"),
        ("line_items.1.quantity", "error"),
    ]
    assert "10 of them on earlier invoices" in again[0].message
    assert po_issues(_invoice(invoice_number="INV-2"), REG) == []  # without a ledger it passes


def test_rest_of_a_partial_delivery_passes():
    ledger = BilledLedger()
    ledger.record(_invoice(lines=[("Torque wrench", "4", "45.50")]), "inv-1.pdf")
    rest = _invoice(lines=[("Torque wrench", "6", "45.50")])
    assert po_issues(rest, REG, ledger=ledger) == []
    one_more = _invoice(lines=[("Torque wrench", "7", "45.50")])
    assert [i.field for i in po_issues(one_more, REG, ledger=ledger)] == ["line_items.0.quantity"]


def test_credit_note_gives_units_back(tmp_path):
    ledger = BilledLedger(tmp_path / "billed.jsonl")
    ledger.record(_invoice(lines=[("Torque wrench", "10", "45.50")]), "inv-1.pdf")
    credit = _invoice(document_type="credit_note", lines=[("Torque wrench", "3", "-45.50")])
    ledger.record(credit, "cn-1.pdf")
    ledger.save()
    assert BilledLedger(tmp_path / "billed.jsonl").billed("PO-4500012", "torque wrench") == 7


def test_ledger_ignores_invoices_without_po_and_save_without_path_is_a_no_op(tmp_path):
    ledger = BilledLedger()
    ledger.record(_invoice(po_number=None), "x.pdf")
    ledger.save()
    assert ledger.billed(None, "Torque wrench") == 0


# --- three-way match with goods receipts ------------------------------------

RECEIVED = GoodsReceiptRegister.from_csv(
    "po_number;description;quantity\n"
    "PO-4500012;Torque wrench;6\n"
    "PO-4500012;Torque wrench;4\n"
    "PO-4500012;Safety gloves (pair);20\n"
)


def _three_way(invoice: Invoice, **kwargs) -> list[Issue]:
    return po_issues(invoice, REG, receipts=RECEIVED, **kwargs)


def test_billing_what_was_received_passes():
    assert _three_way(_invoice(lines=[("Torque wrench", "10", "45.50")])) == []
    assert _three_way(_invoice(lines=[("Safety gloves (pair)", "20", "6.90")])) == []


def test_billing_more_than_received_is_an_error():
    issues = _three_way(_invoice())  # 40 gloves billed, 20 arrived
    assert [(i.field, i.severity) for i in issues] == [("line_items.1.quantity", "error")]
    assert "40 x 'Safety gloves (pair)' billed, 20 received" in issues[0].message


def test_order_with_nothing_received_says_so():
    nothing = GoodsReceiptRegister.from_csv("po_number;description;quantity\nPO-1;Desk;1\n")
    issues = po_issues(_invoice(), REG, receipts=nothing)
    assert [i.field for i in issues] == ["line_items.0.quantity", "line_items.1.quantity"]
    assert issues[0].message.endswith("0 received, nothing received on the order")


def test_received_quantity_counts_units_billed_on_earlier_invoices():
    ledger = BilledLedger()
    ledger.record(_invoice(lines=[("Safety gloves (pair)", "15", "6.90")]), "inv-1.pdf")
    rest = _invoice(lines=[("Safety gloves (pair)", "5", "6.90")])
    assert _three_way(rest, ledger=ledger) == []
    too_many = _invoice(lines=[("Safety gloves (pair)", "6", "6.90")])
    issues = _three_way(too_many, ledger=ledger)
    assert "15 of them on earlier invoices, 20 received" in issues[0].message


def test_more_than_ordered_is_reported_once_not_also_against_the_receipt():
    issues = _three_way(_invoice(lines=[("Torque wrench", "12", "45.50")]))
    assert len(issues) == 1
    assert issues[0].message.endswith("10 ordered")


def test_credit_note_is_not_matched_against_receipts():
    credit = _invoice(document_type="credit_note", lines=[("Safety gloves (pair)", "40", "-6.90")])
    assert _three_way(credit) == []


def test_service_lines_marked_no_goods_receipt_skip_the_receipt_check():
    text = (
        "po_number;supplier_vat_id;description;quantity;unit_price;goods_receipt\n"
        "PO-4500012;FI07375462;Torque wrench;10;45.50;yes\n"
        "PO-4500012;FI07375462;Installation, hour;8;80.00;No\n"
    )
    orders = PurchaseOrderRegister.from_csv(text)
    assert [ln.receipt_required for ln in orders.get("PO-4500012").lines] == [True, False]
    lines = [("Torque wrench", "10", "45.50"), ("Installation, hour", "8", "80.00")]
    issues = po_issues(_invoice(lines=lines), orders, receipts=RECEIVED)
    assert issues == []  # 10 wrenches received; the hours need no receipt
    more_hours = _invoice(lines=[("Installation, hour", "9", "80.00")])
    assert [i.message for i in po_issues(more_hours, orders, receipts=RECEIVED)] == [
        "9 x 'Installation, hour' billed, 8 ordered"
    ]
    assert PurchaseOrderRegister.from_csv(orders.to_csv()).orders == orders.orders


def test_goods_receipt_flag_must_be_yes_or_no():
    text = (
        "po_number;supplier_vat_id;description;quantity;unit_price;goods_receipt\n"
        "PO-1;FI1;Desk;1;1;maybe\n"
    )
    with pytest.raises(PurchaseOrderError, match="goods_receipt 'maybe' is not yes or no"):
        PurchaseOrderRegister.from_csv(text)
