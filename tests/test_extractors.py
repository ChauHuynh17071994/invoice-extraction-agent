from datetime import date
from decimal import Decimal

import pytest

from invoice_agent.extractors import ExtractionError, RegexExtractor, parse_date, parse_money
from invoice_agent.pdf_text import pdf_to_text
from invoice_agent.synth import make_invoice, render_pdf


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("1,234.50", "1234.50"),
        ("1 234,50", "1234.50"),
        ("1.234,50", "1234.50"),
        ("95,00", "95.00"),
        ("2480.00", "2480.00"),
    ],
)
def test_parse_money_handles_common_formats(text, expected):
    assert parse_money(text) == Decimal(expected)


@pytest.mark.parametrize("text", ["2026-07-04", "04.07.2026", "04 Jul 2026"])
def test_parse_date_handles_common_formats(text):
    assert parse_date(text) == date(2026, 7, 4)


@pytest.mark.parametrize("seed", range(1, 13))
def test_baseline_recovers_synthetic_invoices(tmp_path, seed):
    item = make_invoice(seed)
    text = pdf_to_text(render_pdf(item, tmp_path / "inv.pdf")).text
    got = RegexExtractor().extract(text)
    truth = item.invoice
    assert got.invoice_number == truth.invoice_number
    assert got.issue_date == truth.issue_date
    assert got.total == truth.total
    assert got.supplier.vat_id == truth.supplier.vat_id
    assert len(got.line_items) == len(truth.line_items)
    assert got == truth  # the clean synthetic layouts are fully recoverable by rules


def test_baseline_reports_partial_data_when_schema_fails():
    with pytest.raises(ExtractionError) as exc:
        RegexExtractor().extract("INVOICE\nAcme Oy\nInvoice number: A-1\n")
    assert exc.value.partial["invoice_number"] == "A-1"


FINNISH_TEXT = """\
LASKU
Revontuli Cleaning Oy
Kauppakatu 21, 40100 Jyväskylä
Y-tunnus: FI 2345 6782

Asiakas / Customer:
Aalto Bakery Oy
Leipurinkuja 2, 90100 Oulu

Laskun numero: LASKU-2026-0007
Päiväys: 03.11.2026
Eräpäivä: 17.11.2026
Viitenumero: 1234 5612

Description                 Qty   Unit price  VAT %   Amount
Floor cleaning, m2          120   1,85        25.5    222,00

Subtotal   222,00
VAT        56,61
Total SEK  278,61
"""


def test_baseline_reads_finnish_labels_and_currency():
    inv = RegexExtractor().extract(FINNISH_TEXT)
    assert inv.supplier.name == "Revontuli Cleaning Oy"
    assert inv.supplier.vat_id == "FI23456782"
    assert inv.buyer is not None and inv.buyer.name == "Aalto Bakery Oy"
    assert inv.invoice_number == "LASKU-2026-0007"
    assert inv.issue_date == date(2026, 11, 3)
    assert inv.due_date == date(2026, 11, 17)
    assert inv.payment_reference == "12345612"
    assert inv.currency == "SEK"
    [line] = inv.line_items
    assert (line.quantity, line.unit_price, line.amount) == (120, Decimal("1.85"), Decimal("222"))
    assert inv.total == Decimal("278.61")


def test_baseline_skips_unparseable_due_date():
    text = FINNISH_TEXT.replace("Eräpäivä: 17.11.2026", "Eräpäivä: on receipt")
    assert RegexExtractor().extract(text).due_date is None


@pytest.mark.parametrize("text", ["abc", "1.2.3"])
def test_parse_money_rejects_garbage(text):
    with pytest.raises(ValueError, match="not an amount"):
        parse_money(text)


def test_parse_date_rejects_unknown_format():
    with pytest.raises(ValueError, match="unrecognised date"):
        parse_date("Nov 3rd")


FINNISH_LABELS_TEXT = """
LASKU
Saimaa Freight Oy
Satamatie 3, 53900 Lappeenranta
VAT ID: FI22726507

Laskun nro:                 F-2026-5201
Laskun pvm:                 07.07.2026
Maksettava viimeistään:     21.07.2026
Viite:                      1234 4

Description                          Qty     Unit price     VAT %     Amount
Consulting, hour                     2       95,00          25.5      190,00

Veroton yhteensä                190,00
ALV yhteensä                     48,45
Maksettava SEK                  238,45
"""


def test_baseline_reads_finnish_header_and_totals_labels():
    inv = RegexExtractor().extract(FINNISH_LABELS_TEXT)
    assert inv.invoice_number == "F-2026-5201"
    assert inv.issue_date == date(2026, 7, 7)
    assert inv.due_date == date(2026, 7, 21)
    assert inv.payment_reference == "12344"
    assert (inv.subtotal, inv.vat_total, inv.total) == (
        Decimal("190.00"),
        Decimal("48.45"),
        Decimal("238.45"),
    )
    assert inv.currency == "SEK"


def test_baseline_recovers_every_finnish_labelled_hard_invoice(tmp_path):
    from invoice_agent.metrics import score_invoice
    from invoice_agent.synth import eval_set

    finnish = [i for i in eval_set() if i.labels.get("number") == "Laskun nro"]
    assert finnish
    for item in finnish:
        text = pdf_to_text(render_pdf(item, tmp_path / f"{item.id}.pdf")).text
        assert score_invoice(item.id, RegexExtractor().extract(text), item.invoice).exact, item.id


@pytest.mark.parametrize(
    "line",
    [
        "PO number: PO-4500012",
        "PO no.: PO-4500012",
        "Purchase order: PO-4500012",
        "Your order no: PO-4500012",
        "Tilausnumero: PO-4500012",
    ],
)
def test_baseline_reads_the_po_number(line):
    text = FINNISH_TEXT.replace("Viitenumero: 1234 5612", f"Viitenumero: 1234 5612\n{line}")
    assert RegexExtractor().extract(text).po_number == "PO-4500012"


def test_baseline_has_no_po_number_when_none_is_printed():
    assert RegexExtractor().extract(FINNISH_TEXT).po_number is None
    text = FINNISH_TEXT.replace("Viitenumero: 1234 5612", "Viitenumero: 1234 5612\nPO number: -")
    assert RegexExtractor().extract(text).po_number is None


@pytest.mark.parametrize(
    ("terms", "expected"),
    [
        ("2 % 10 days, net 30 days", (Decimal("2"), 10)),
        ("2 % 8 pv, 14 pv netto", (Decimal("2"), 8)),
        ("1,5 % 7 pv, 21 pv netto", (Decimal("1.5"), 7)),
        ("2/10 net 30", (Decimal("2"), 10)),
        ("14 days net", None),
        ("14 pv netto", None),
    ],
)
def test_parse_cash_discount(terms, expected):
    from invoice_agent.extractors import parse_cash_discount

    found = parse_cash_discount(terms)
    assert (found and (found["percent"], found["days"])) == expected


def test_baseline_reads_the_discount_from_the_terms_line():
    from invoice_agent.synth import make_invoice

    base = make_invoice(3).invoice
    text = (
        "INVOICE\nPohjola Tools Oy\nTeollisuustie 4\nVAT ID: FI12345678\n"
        "Invoice number: INV-1\nInvoice date: 2026-03-01\nDue date: 2026-03-31\n"
        "Payment terms: 2 % 10 days, net 30 days\n"
        "Torque wrench    1    45.50    25.5    45.50\n"
        "Subtotal 45.50\nVAT 11.60\nTotal EUR 57.10\n"
    )
    inv = RegexExtractor().extract(text)
    assert inv.cash_discount is not None
    assert (inv.cash_discount.percent, inv.cash_discount.days) == (Decimal("2"), 10)
    assert base.cash_discount is None
    assert (
        RegexExtractor()
        .extract(text.replace("2 % 10 days, net 30 days", "30 days net"))
        .cash_discount
        is None
    )
