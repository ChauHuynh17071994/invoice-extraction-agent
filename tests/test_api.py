import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from invoice_agent.api import create_app  # noqa: E402
from invoice_agent.claude_extractor import ClaudeExtractor  # noqa: E402
from invoice_agent.synth import make_invoice, render_pdf  # noqa: E402


@pytest.fixture
def pdf_bytes(tmp_path):
    item = make_invoice(6)
    return item, render_pdf(item, tmp_path / "inv.pdf").read_bytes()


def test_health():
    assert TestClient(create_app()).get("/health").json()["status"] == "ok"


def test_extract_pdf_with_baseline(pdf_bytes):
    item, data = pdf_bytes
    resp = TestClient(create_app()).post(
        "/extract", files={"file": ("inv.pdf", data, "application/pdf")}
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] and body["source"] == "inv.pdf"
    assert body["invoice"] == item.invoice.to_json_dict()


def test_extract_with_injected_claude_extractor(pdf_bytes, fake_client, tmp_path):
    item, data = pdf_bytes
    wrong = item.invoice.to_json_dict() | {"invoice_number": "NOT-ON-THE-PDF"}
    client = fake_client([wrong])
    app = create_app(lambda: ClaudeExtractor(client=client), review_queue=tmp_path / "q.jsonl")
    body = TestClient(app).post("/extract", files={"file": ("a.pdf", data)}).json()
    assert body["extractor"].startswith("claude:")
    assert body["needs_review"] is True
    assert (tmp_path / "q.jsonl").read_text().count("NOT-ON-THE-PDF") == 1


def test_rejects_non_pdf():
    resp = TestClient(create_app()).post("/extract", files={"file": ("a.txt", b"hello")})
    assert resp.status_code == 415


def test_unparseable_invoice_is_422(tmp_path):
    from fpdf import FPDF

    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("Helvetica", size=12)
    pdf.cell(0, 10, "Meeting notes, not an invoice at all.")
    path = tmp_path / "notes.pdf"
    pdf.output(str(path))
    resp = TestClient(create_app()).post("/extract", files={"file": ("n.pdf", path.read_bytes())})
    assert resp.status_code == 422
