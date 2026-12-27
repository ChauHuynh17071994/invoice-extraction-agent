import json
from decimal import Decimal

from pypdf import PdfReader

from invoice_agent.pdf_text import pdf_to_text
from invoice_agent.schema import Invoice
from invoice_agent.synth import (
    eval_set,
    finnish_iban,
    finnish_reference,
    finnish_vat_id,
    generate,
    make_hard_invoice,
    make_invoice,
    render_pdf,
)


def test_same_seed_gives_same_invoice():
    assert make_invoice(7) == make_invoice(7)
    assert make_invoice(7).invoice != make_invoice(8).invoice


def test_ground_truth_totals_are_consistent():
    for seed in range(1, 40):
        inv = make_invoice(seed).invoice
        assert inv.subtotal == sum(line.amount for line in inv.line_items)
        assert inv.total == inv.subtotal + inv.vat_total
        for line in inv.line_items:
            assert line.amount == (line.quantity * line.unit_price).quantize(Decimal("0.01"))
        assert inv.due_date > inv.issue_date


def test_finnish_reference_check_digit():
    # Worked example: base 123, weights 7-3-1 from the right: 3*7 + 2*3 + 1*1 = 28 -> 2
    assert finnish_reference(123) == "1232"
    assert finnish_reference(1000) == "10003"


def test_finnish_iban_passes_mod97():
    iban = finnish_iban("12345600000785")
    assert iban == "FI2112345600000785"
    rearranged = iban[4:] + iban[:4]
    numeric = "".join(str(int(ch, 36)) for ch in rearranged)
    assert int(numeric) % 97 == 1


def test_finnish_vat_id_has_valid_y_tunnus_check_digit():
    import random

    rng = random.Random(3)
    for _ in range(20):
        vat = finnish_vat_id(rng)
        body, check = vat[2:9], int(vat[9])
        remainder = sum(int(d) * w for d, w in zip(body, [7, 9, 10, 5, 8, 4, 2], strict=True)) % 11
        assert check == (0 if remainder == 0 else 11 - remainder)


def test_generate_writes_pdf_and_ground_truth(tmp_path):
    items = generate(tmp_path, count=3)
    for item in items:
        truth = Invoice.model_validate(json.loads((tmp_path / f"{item.id}.json").read_text()))
        assert truth == item.invoice
        text = PdfReader(tmp_path / f"{item.id}.pdf").pages[0].extract_text()
        assert item.invoice.invoice_number in text
        assert item.invoice.supplier.name in text
        assert item.invoice.iban in text


def test_hard_variant_keeps_the_clean_seed_stable():
    assert make_invoice(4) == make_invoice(4)
    hard = make_hard_invoice(4)
    assert hard.variant == "hard" and hard.id == "hard-004"
    assert hard.invoice.invoice_number == make_invoice(4).invoice.invoice_number


def test_hard_variants_cover_every_kind_of_difficulty():
    items = [make_hard_invoice(seed) for seed in range(1, 16)]
    assert any(i.invoice.buyer is None for i in items)
    assert any(i.invoice.due_date is None for i in items)
    assert any(i.invoice.payment_reference is None for i in items)
    assert any(i.invoice.currency != "EUR" for i in items)
    assert any(i.totals_left for i in items)
    assert any(i.money_style == "dot-comma" for i in items)
    assert len({i.labels["total"] for i in items}) > 1


def test_hard_pdf_shows_what_the_ground_truth_says(tmp_path):
    items = [make_hard_invoice(seed) for seed in range(1, 16)]
    item = next(i for i in items if i.money_style == "dot-comma" and i.invoice.buyer is None)
    text = pdf_to_text(render_pdf(item, tmp_path / "h.pdf")).text
    assert item.labels["total"] in text
    assert "Bill to" not in text and "Customer" not in text
    assert f"{item.labels['total']} {item.invoice.currency}" in text


def test_eval_set_is_30_fixed_invoices_half_hard():
    items = eval_set()
    assert len(items) == 30
    assert [i.variant for i in items].count("hard") == 15
    assert len({i.id for i in items}) == 30
    assert [i.invoice for i in eval_set()] == [i.invoice for i in items]


def test_generated_identifiers_pass_the_finnish_validators():
    from invoice_agent.finnish import is_valid_iban, is_valid_payment_reference, is_valid_y_tunnus
    from invoice_agent.synth import make_invoice

    finnish = 0
    for seed in range(1, 21):
        inv = make_invoice(seed).invoice
        if inv.supplier.vat_id.startswith("FI"):
            assert is_valid_y_tunnus(inv.supplier.vat_id)
        assert is_valid_iban(inv.iban)
        assert is_valid_payment_reference(inv.payment_reference)
        finnish += inv.supplier.vat_id.startswith("FI")
    assert finnish > 0


def test_supplier_register_knows_every_generated_supplier_and_account():
    from invoice_agent.suppliers import register_issues
    from invoice_agent.synth import eval_set, supplier_register

    items = eval_set()
    register = supplier_register(items)
    assert len({s.supplier_id for s in register.suppliers}) == len(register)
    for item in items:
        assert register_issues(item.invoice, register) == [], item.id


def test_generate_writes_a_supplier_register(tmp_path, capsys):
    from invoice_agent.cli import main
    from invoice_agent.suppliers import SupplierRegister

    path = tmp_path / "master" / "suppliers.csv"
    assert (
        main(["generate", str(tmp_path / "in"), "--count", "3", "--supplier-register", str(path)])
        == 0
    )
    register = SupplierRegister.load(path)
    assert 1 <= len(register) <= 3
    assert "register of" in capsys.readouterr().err


def test_purchase_orders_match_the_invoices_that_cite_them(tmp_path):
    from invoice_agent.extractors import RegexExtractor
    from invoice_agent.pdf_text import pdf_to_text
    from invoice_agent.purchase_orders import PurchaseOrderRegister, po_issues
    from invoice_agent.synth import (
        make_hard_invoice,
        purchase_orders,
        render_pdf,
        with_purchase_orders,
    )

    # seed 17 has Finnish labels (Tilausnumero), which the baseline reads
    items = with_purchase_orders([make_invoice(1), make_invoice(4), make_hard_invoice(17)])
    assert [it.invoice.po_number for it in items] == ["PO-4500001", "PO-4500002", "PO-4500003"]
    orders = PurchaseOrderRegister.from_csv(purchase_orders(items).to_csv())
    assert len(orders) == 3
    for item in items:
        text = pdf_to_text(render_pdf(item, tmp_path / f"{item.id}.pdf")).text
        extracted = RegexExtractor().extract(text)
        assert extracted.po_number == item.invoice.po_number
        assert po_issues(extracted, orders) == []


def test_invoices_without_po_print_no_po_line(tmp_path):
    from invoice_agent.pdf_text import pdf_to_text
    from invoice_agent.synth import purchase_orders, render_pdf

    item = make_invoice(2)
    text = pdf_to_text(render_pdf(item, tmp_path / "a.pdf")).text
    assert "PO number" not in text
    assert len(purchase_orders([item])) == 0


def test_goods_receipts_cover_what_the_invoices_bill():
    from invoice_agent.purchase_orders import po_issues
    from invoice_agent.synth import (
        goods_receipts,
        make_credit_note,
        make_invoice,
        purchase_orders,
        with_purchase_orders,
    )

    items = with_purchase_orders([make_invoice(1), make_invoice(4), make_credit_note(2)])
    receipts = goods_receipts(items)
    orders = purchase_orders(items)
    invoices = [it.invoice for it in items[:2]]
    assert len(receipts) == sum(len(inv.line_items) for inv in invoices)  # no credit note
    assert receipts.lines[0].received_on == invoices[0].issue_date.isoformat()
    for inv in invoices:
        assert po_issues(inv, orders, receipts=receipts) == []


def test_generate_writes_goods_receipts(tmp_path, capsys):
    from invoice_agent.cli import main
    from invoice_agent.goods_receipts import GoodsReceiptRegister

    grn, po = tmp_path / "grn.csv", tmp_path / "po.csv"
    args = ["generate", str(tmp_path / "in"), "--count", "2", "--purchase-orders", str(po)]
    assert main([*args, "--goods-receipts", str(grn)]) == 0
    assert "goods receipt lines" in capsys.readouterr().err
    assert GoodsReceiptRegister.load(grn).has_order("PO-4500002")
    no_po = ["generate", str(tmp_path / "x"), "--goods-receipts", str(grn)]
    assert main(no_po) == 2
    assert "--goods-receipts needs --purchase-orders" in capsys.readouterr().err


def test_payment_terms_follow_the_supplier_and_survive_the_pdf(tmp_path):
    from invoice_agent.extractors import RegexExtractor
    from invoice_agent.pdf_text import pdf_to_text
    from invoice_agent.synth import (
        DISCOUNT_TERMS,
        make_invoice,
        render_pdf,
        with_payment_terms,
    )

    items = with_payment_terms([make_invoice(s) for s in range(1, 61)])
    with_discount = [it for it in items if it.invoice.cash_discount]
    assert with_discount, "seeds 1-60 should include discount suppliers"
    for it in items:
        inv = it.invoice
        net = (inv.due_date - inv.issue_date).days
        if inv.cash_discount:
            assert inv.supplier.name in DISCOUNT_TERMS and net in (14, 30)
            assert inv.cash_discount.days < net
        else:
            assert inv.supplier.name not in DISCOUNT_TERMS or net == 7
    item = with_discount[0]
    pdf = render_pdf(item, tmp_path / "terms.pdf")
    got = RegexExtractor().extract(pdf_to_text(pdf).text)
    assert got.cash_discount == item.invoice.cash_discount


def test_finnish_payment_terms_wording():
    from invoice_agent.schema import CashDiscount
    from invoice_agent.synth import make_invoice, payment_terms_line

    inv = make_invoice(1).invoice
    net = (inv.due_date - inv.issue_date).days
    inv = inv.model_copy(update={"cash_discount": CashDiscount(percent="1.5", days=5)})
    assert payment_terms_line(inv, finnish=True) == ("Maksuehto", f"1,5 % 5 pv, {net} pv netto")
    assert payment_terms_line(inv) == ("Payment terms", f"1.5 % 5 days, net {net} days")
