import pytest
from fpdf import FPDF

from invoice_agent.pdf_text import NoTextLayerError, pdf_to_text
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
