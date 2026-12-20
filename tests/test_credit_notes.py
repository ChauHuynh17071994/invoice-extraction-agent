"""Credit notes through the whole offline path: PDF -> text -> baseline -> checks -> confidence."""

import json
from datetime import date

import pytest

from invoice_agent.cli import main
from invoice_agent.extractors import RegexExtractor
from invoice_agent.pdf_text import pdf_to_text
from invoice_agent.pipeline import ExtractionResult, run_extraction
from invoice_agent.review import field_confidence, low_confidence
from invoice_agent.synth import make_credit_note, make_invoice, render_pdf
from invoice_agent.validation import validate_invoice

TODAY = date(2026, 12, 31)


def _text(item, tmp_path):
    return pdf_to_text(render_pdf(item, tmp_path / f"{item.id}.pdf")).text


@pytest.mark.parametrize("seed", range(1, 21))
def test_baseline_reads_a_credit_note_exactly(seed, tmp_path):
    item = make_credit_note(seed)
    text = _text(item, tmp_path)
    result = run_extraction(RegexExtractor(), text, today=TODAY)
    assert result.invoice == item.invoice
    assert result.invoice.total < 0
    assert result.ok and low_confidence(field_confidence(result, text)) == []


def _scores(invoice, text):
    result = ExtractionResult(invoice, validate_invoice(invoice, today=TODAY), "test")
    return field_confidence(result, text)


def test_credit_note_recorded_as_an_invoice_goes_to_review(tmp_path):
    item = make_credit_note(3)
    wrong = make_invoice(3).invoice.model_copy(
        update={"invoice_number": item.invoice.invoice_number, "due_date": None}
    )
    assert low_confidence(_scores(wrong, _text(item, tmp_path))) == ["document_type"]


def test_invoice_recorded_as_a_credit_note_goes_to_review(tmp_path):
    text = _text(make_invoice(3), tmp_path)
    assert "document_type" in low_confidence(_scores(make_credit_note(3).invoice, text))


def test_amounts_printed_without_a_minus_sign_are_still_grounded(tmp_path):
    item = make_credit_note(3)
    text = _text(item, tmp_path).replace("-", " ")
    scores = _scores(item.invoice, text)
    assert scores["total"] == scores["line_items.0"] == 1.0


def test_generate_credit_notes(tmp_path):
    assert main(["generate", str(tmp_path), "--count", "2", "--credit-notes"]) == 0
    truth = json.loads((tmp_path / "credit-001.json").read_text(encoding="utf-8"))
    assert truth["document_type"] == "credit_note"
