from datetime import date
from decimal import Decimal

from invoice_agent.extractors import RegexExtractor
from invoice_agent.pdf_text import pdf_to_text
from invoice_agent.pipeline import ExtractionResult
from invoice_agent.review import ReviewQueue, field_confidence, is_grounded, triage
from invoice_agent.synth import make_invoice, render_pdf
from invoice_agent.validation import validate_invoice

TODAY = date(2026, 12, 31)


def _text(tmp_path, seed):
    item = make_invoice(seed)
    return item, pdf_to_text(render_pdf(item, tmp_path / f"{seed}.pdf")).text


def _result(invoice):
    return ExtractionResult(invoice, validate_invoice(invoice, today=TODAY), "test")


def test_grounding_accepts_any_print_format():
    assert is_grounded(Decimal("1234.50"), "Total 1 234,50")
    assert is_grounded(Decimal("1234.50"), "Total 1,234.50")
    assert is_grounded(Decimal("1234.50"), "Total 1.234,50")
    assert is_grounded(date(2026, 7, 4), "Invoice date: 04.07.2026")
    assert is_grounded("FI 4950 0090 0000 0000 01", "IBAN: FI4950009000000000 01")
    assert not is_grounded(Decimal("99.00"), "Total 1 234,50")


def test_grounding_needs_the_whole_number_not_a_substring():
    assert not is_grounded(Decimal("99.00"), "Total 199.00")
    assert not is_grounded(Decimal("234.50"), "Total 1,234.50")
    assert not is_grounded("INV-2026-001", "Invoice number: INV-2026-0012")
    assert is_grounded(Decimal("99.00"), "Qty 2   49.50   99.00")


def test_clean_extraction_is_fully_confident(tmp_path):
    item, text = _text(tmp_path, 7)
    scores = field_confidence(_result(RegexExtractor().extract(text)), text)
    assert min(scores.values()) == 1.0
    assert f"line_items.{len(item.invoice.line_items) - 1}" in scores


def test_ungrounded_and_failing_fields_get_low_scores(tmp_path):
    item, text = _text(tmp_path, 7)
    inv = item.invoice.model_copy(
        update={"invoice_number": "MADE-UP-1", "total": item.invoice.total + 1}
    )
    scores = field_confidence(_result(inv), text)
    assert scores["invoice_number"] == 0.5
    assert scores["total"] == 0.2


def test_triage_queues_only_low_confidence_invoices(tmp_path):
    item, text = _text(tmp_path, 8)
    queue = ReviewQueue(tmp_path / "queue" / "review.jsonl")

    _, flagged = triage("good.pdf", _result(item.invoice), text, queue)
    assert not flagged and queue.entries() == []

    bad = item.invoice.model_copy(update={"invoice_number": "MADE-UP-1"})
    _, flagged = triage("bad.pdf", _result(bad), text, queue)
    assert flagged
    [entry] = queue.entries()
    assert entry["source"] == "bad.pdf"
    assert entry["low_confidence"] == ["invoice_number"]
    assert entry["invoice"]["invoice_number"] == "MADE-UP-1"


def test_eur_default_is_doubted_when_another_currency_is_printed():
    inv = make_invoice(7).invoice
    assert field_confidence(_result(inv), "Total 10.00")["currency"] == 1.0
    assert field_confidence(_result(inv), "Total SEK 10.00")["currency"] == 0.5
    assert field_confidence(_result(inv), "Total EUR 10.00 (110.00 SEK)")["currency"] == 1.0


def test_invented_buyer_and_swapped_quantity_and_price_are_doubted(tmp_path):
    item, text = _text(tmp_path, 7)
    line = item.invoice.line_items[0]
    swapped = line.model_copy(update={"quantity": line.unit_price, "unit_price": line.quantity})
    inv = item.invoice.model_copy(
        update={
            "buyer": item.invoice.buyer.model_copy(update={"name": "Someone Else Oy"}),
            "line_items": [swapped, *item.invoice.line_items[1:]],
        }
    )
    scores = field_confidence(_result(inv), text)
    assert scores["buyer.name"] == 0.5
    assert scores["line_items.0"] == 0.5


def test_unit_prices_with_more_than_two_decimals_are_grounded():
    assert is_grounded(Decimal("0.125"), "Screws  1000  0,125  25.5  125,00")
    assert is_grounded(Decimal("45.500"), "Wrench  1  45.50")


def test_missing_due_date_is_doubted_only_when_a_later_date_is_printed():
    inv = make_invoice(7).invoice.model_copy(update={"due_date": None})
    issued = inv.issue_date.strftime("%d.%m.%Y")
    assert "due_date" not in field_confidence(_result(inv), f"Laskun pvm: {issued}")
    assert "due_date" not in field_confidence(_result(inv), f"Dated {issued}, code 99.99.2026")
    assert field_confidence(_result(inv), f"{issued} Eräpäivä 31.12.2026")["due_date"] == 0.5
