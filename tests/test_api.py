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


def test_supplier_register_from_env_flags_an_unknown_supplier(pdf_bytes, tmp_path, monkeypatch):
    _, data = pdf_bytes
    register = tmp_path / "suppliers.csv"
    register.write_text("supplier_id;name;vat_id;ibans\nS-1;Other Oy;FI07375462;\n")
    monkeypatch.setenv("INVOICE_AGENT_SUPPLIERS", str(register))
    body = TestClient(create_app()).post("/extract", files={"file": ("a.pdf", data)}).json()
    assert body["needs_review"] is True
    assert any("not in the supplier register" in issue for issue in body["issues"])


def test_empty_supplier_register_variable_means_no_register(pdf_bytes, monkeypatch):
    # .env.example ships INVOICE_AGENT_SUPPLIERS= (empty); that must not try to open "".
    _, data = pdf_bytes
    monkeypatch.setenv("INVOICE_AGENT_SUPPLIERS", "")
    body = TestClient(create_app()).post("/extract", files={"file": ("a.pdf", data)}).json()
    assert body["ok"] and not body["needs_review"]


def test_purchase_orders_from_env_flag_an_invoice_without_po(pdf_bytes, tmp_path, monkeypatch):
    _, data = pdf_bytes
    orders = tmp_path / "orders.csv"
    orders.write_text(
        "po_number;supplier_vat_id;currency;description;quantity;unit_price\n"
        "PO-1;FI07375462;EUR;Desk;1;100\n"
    )
    monkeypatch.setenv("INVOICE_AGENT_PURCHASE_ORDERS", str(orders))
    body = TestClient(create_app()).post("/extract", files={"file": ("a.pdf", data)}).json()
    assert body["needs_review"] is True
    assert "po_number: no purchase order number on the invoice" in body["issues"]


def test_empty_purchase_orders_variable_means_no_match(pdf_bytes, monkeypatch):
    _, data = pdf_bytes
    monkeypatch.setenv("INVOICE_AGENT_PURCHASE_ORDERS", "")
    body = TestClient(create_app()).post("/extract", files={"file": ("a.pdf", data)}).json()
    assert body["ok"] and not body["needs_review"]


def test_po_ledger_from_env_is_read_on_every_request(tmp_path, monkeypatch):
    from invoice_agent.synth import purchase_orders, with_purchase_order

    item = with_purchase_order(make_invoice(6), "PO-4500001")
    data = render_pdf(item, tmp_path / "po.pdf").read_bytes()
    orders, ledger = tmp_path / "orders.csv", tmp_path / "billed.jsonl"
    orders.write_text(purchase_orders([item]).to_csv())
    monkeypatch.setenv("INVOICE_AGENT_PURCHASE_ORDERS", str(orders))
    monkeypatch.setenv("INVOICE_AGENT_PO_LEDGER", str(ledger))
    client = TestClient(create_app())
    assert client.post("/extract", files={"file": ("a.pdf", data)}).json()["ok"] is True

    from invoice_agent.purchase_orders import BilledLedger

    billed = BilledLedger(ledger)  # what export-csv --po-ledger does after posting
    billed.record(item.invoice, "a.pdf")
    billed.save()
    body = client.post("/extract", files={"file": ("b.pdf", data)}).json()
    assert body["needs_review"] is True and body["ok"] is False


def test_goods_receipts_from_env_are_read_on_every_request(tmp_path, monkeypatch):
    from invoice_agent.synth import purchase_orders, with_purchase_order

    item = with_purchase_order(make_invoice(6), "PO-4500001")
    data = render_pdf(item, tmp_path / "po.pdf").read_bytes()
    orders, grn = tmp_path / "orders.csv", tmp_path / "grn.csv"
    orders.write_text(purchase_orders([item]).to_csv())
    grn.write_text("po_number;description;quantity\n")
    monkeypatch.setenv("INVOICE_AGENT_PURCHASE_ORDERS", str(orders))
    monkeypatch.setenv("INVOICE_AGENT_GOODS_RECEIPTS", str(grn))
    client = TestClient(create_app())
    body = client.post("/extract", files={"file": ("a.pdf", data)}).json()
    assert body["needs_review"] is True
    assert any("nothing received on the order" in issue for issue in body["issues"])

    lines = [f"PO-4500001;{ln.description};{ln.quantity}" for ln in item.invoice.line_items]
    grn.write_text("po_number;description;quantity\n" + "\n".join(lines) + "\n")
    assert client.post("/extract", files={"file": ("b.pdf", data)}).json()["ok"] is True


def test_broken_goods_receipts_stop_the_service_at_start_up(tmp_path, monkeypatch):
    from invoice_agent.goods_receipts import GoodsReceiptError

    orders, grn = tmp_path / "orders.csv", tmp_path / "grn.csv"
    orders.write_text("po_number;supplier_vat_id;description;quantity;unit_price\n")
    grn.write_text("po_number;quantity\n")
    monkeypatch.setenv("INVOICE_AGENT_PURCHASE_ORDERS", str(orders))
    monkeypatch.setenv("INVOICE_AGENT_GOODS_RECEIPTS", str(grn))
    with pytest.raises(GoodsReceiptError):
        create_app()
