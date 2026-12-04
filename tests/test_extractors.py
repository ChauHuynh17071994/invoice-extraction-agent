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
