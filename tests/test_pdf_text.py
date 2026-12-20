from dataclasses import replace
from datetime import date
from decimal import Decimal

import pytest
from fpdf import FPDF

from invoice_agent.extractors import RegexExtractor
from invoice_agent.pdf_text import NoTextLayerError, pdf_to_text
from invoice_agent.pipeline import run_extraction
from invoice_agent.review import field_confidence, low_confidence
from invoice_agent.synth import make_invoice, render_pdf


@pytest.fixture
def invoice_pdf(tmp_path):
    item = make_invoice(5)
    return item, render_pdf(item, tmp_path / "inv.pdf")


def test_layout_mode_keeps_line_items_on_one_row(invoice_pdf):
    item, path = invoice_pdf
    result = pdf_to_text(path)
    assert result.mode == "layout" and result.pages == 1
    line = item.invoice.line_items[0]
    row = next(r for r in result.text.splitlines() if line.description in r)
    assert str(line.quantity) in row.replace(line.description, "")


def test_accepts_bytes(invoice_pdf):
    item, path = invoice_pdf
    assert item.invoice.invoice_number in pdf_to_text(path.read_bytes()).text


def test_falls_back_to_plain_when_layout_fails(invoice_pdf, monkeypatch):
    from invoice_agent import pdf_text

    real = pdf_text._extract

    def broken_layout(reader, mode):
        if mode == "layout":
            raise RuntimeError("layout parser crashed")
        return real(reader, mode)

    monkeypatch.setattr(pdf_text, "_extract", broken_layout)
    result = pdf_to_text(invoice_pdf[1])
    assert result.mode == "plain"
    assert invoice_pdf[0].invoice.invoice_number in result.text


def test_pdf_without_text_layer_is_rejected(tmp_path):
    pdf = FPDF()
    pdf.add_page()
    pdf.rect(10, 10, 50, 50)  # drawing only, like a scanned page without OCR
    path = tmp_path / "scan.pdf"
    pdf.output(str(path))
    with pytest.raises(NoTextLayerError):
        pdf_to_text(path)


def test_garbage_is_not_a_pdf():
    with pytest.raises(ValueError, match="not a readable PDF"):
        pdf_to_text(b"hello, I am not a pdf")


def _encrypted(tmp_path, user_password):
    from pypdf import PdfReader, PdfWriter

    writer = PdfWriter(clone_from=PdfReader(render_pdf(make_invoice(1), tmp_path / "plain.pdf")))
    writer.encrypt(user_password=user_password, owner_password="owner", algorithm="RC4-128")
    path = tmp_path / "locked.pdf"
    writer.write(path)
    return path


def test_password_protected_pdf_is_reported_as_such(tmp_path):
    with pytest.raises(ValueError, match="password-protected"):
        pdf_to_text(_encrypted(tmp_path, "secret"))


def test_pdf_with_owner_password_only_is_still_readable(tmp_path):
    assert make_invoice(1).invoice.invoice_number in pdf_to_text(_encrypted(tmp_path, "")).text


def test_line_items_survive_a_page_break(tmp_path):
    base = make_invoice(1)
    line = base.invoice.line_items[0]
    lines = [line.model_copy(update={"description": f"Item {n:03d}"}) for n in range(1, 91)]
    net = line.amount * len(lines)
    vat = (net * line.vat_rate / 100).quantize(Decimal("0.01"))
    invoice = base.invoice.model_copy(
        update={"line_items": lines, "subtotal": net, "vat_total": vat, "total": net + vat}
    )
    pdf = pdf_to_text(render_pdf(replace(base, invoice=invoice), tmp_path / "long.pdf"))
    assert pdf.pages == 3

    result = run_extraction(RegexExtractor(), pdf.text, today=date(2026, 12, 31))

    assert result.invoice == invoice
    assert result.ok
    assert low_confidence(field_confidence(result, pdf.text)) == []
