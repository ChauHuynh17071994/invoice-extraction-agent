import csv
import io
from decimal import Decimal

from invoice_agent.export import (
    HEADER_COLUMNS,
    ITEM_COLUMNS,
    ExportOptions,
    header_row,
    item_rows,
    to_csv,
    write_csv,
)
from invoice_agent.synth import make_credit_note, make_invoice


def _rows(text: str, delimiter: str = ";") -> list[dict[str, str]]:
    return list(csv.DictReader(io.StringIO(text), delimiter=delimiter))


def test_header_row_matches_the_invoice():
    inv = make_invoice(3).invoice
    row = header_row(inv)
    assert tuple(row) == HEADER_COLUMNS
    assert row["invoice_no"] == inv.invoice_number
    assert row["supplier_id"] == inv.supplier.vat_id
    assert row["invoice_date"] == inv.issue_date.isoformat()
    assert Decimal(row["gross_amount"]) == inv.total
    assert row["line_count"] == str(len(inv.line_items))


def test_item_rows_sum_back_to_the_header_amounts():
    inv = make_invoice(7).invoice
    rows = item_rows(inv)
    assert [tuple(r) for r in rows] == [ITEM_COLUMNS] * len(inv.line_items)
    assert [r["line_no"] for r in rows] == [str(n) for n in range(1, len(rows) + 1)]
    assert sum(Decimal(r["net_amount"]) for r in rows) == inv.subtotal
    vat = sum(Decimal(r["vat_amount"]) for r in rows)
    assert abs(vat - inv.vat_total) <= Decimal("0.01") * len(rows)


def test_tax_codes_and_company_are_applied():
    inv = make_invoice(2).invoice
    options = ExportOptions(company="FI01", tax_codes={"25.5": "FI-STD", "14": "FI-RED1"})
    rows = item_rows(inv, options)
    assert {r["company"] for r in rows} == {"FI01"}
    for r in rows:
        expected = {"25.5": "FI-STD", "14": "FI-RED1"}.get(r["vat_rate"], r["vat_rate"])
        assert r["tax_code"] == expected


def test_missing_optional_fields_export_as_empty_strings():
    inv = make_invoice(4).invoice.model_copy(
        update={"due_date": None, "payment_reference": None, "iban": None}
    )
    row = header_row(inv)
    assert (row["due_date"], row["payment_reference"], row["iban"]) == ("", "", "")


def test_to_csv_round_trips_and_joins_on_invoice_no():
    invoices = [make_invoice(s).invoice for s in (1, 2, 3)]
    headers, items = to_csv(invoices)
    head_rows, line_rows = _rows(headers), _rows(items)
    assert [r["invoice_no"] for r in head_rows] == [i.invoice_number for i in invoices]
    for head in head_rows:
        lines = [r for r in line_rows if r["invoice_no"] == head["invoice_no"]]
        assert len(lines) == int(head["line_count"])


def test_write_csv_uses_utf8_bom_and_the_delimiter(tmp_path):
    inv = make_invoice(1).invoice
    inv = inv.model_copy(update={"supplier": inv.supplier.model_copy(update={"name": "Pöllö Oy"})})
    head, items = write_csv([inv], tmp_path, ExportOptions(delimiter=","))
    raw = head.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")
    rows = _rows(raw.decode("utf-8-sig"), delimiter=",")
    assert rows[0]["supplier_name"] == "Pöllö Oy"
    assert items.name == "supplier_invoice_items.csv"


def test_supplier_text_cannot_start_a_spreadsheet_formula():
    inv = make_invoice(3).invoice
    line = inv.line_items[0].model_copy(update={"description": "@SUM(1+1)*cmd|' /C calc'!A0"})
    supplier = inv.supplier.model_copy(update={"name": '=HYPERLINK("http://x")'})
    evil = inv.model_copy(update={"supplier": supplier, "line_items": [line]})
    assert header_row(evil)["supplier_name"].startswith("'=")
    assert item_rows(evil)[0]["description"].startswith("'@")
    # ordinary text and amounts are left alone, negative ones included
    credit = inv.model_copy(update={"total": Decimal("-12.50")})
    assert header_row(credit)["gross_amount"] == "-12.50"
    assert header_row(credit)["supplier_name"] == inv.supplier.name


def test_credit_notes_are_marked_and_negative_in_both_files():
    invoice, credit = make_invoice(3).invoice, make_credit_note(3).invoice
    headers, items = (_rows(text) for text in to_csv([invoice, credit]))
    assert [r["document_type"] for r in headers] == ["INVOICE", "CREDIT"]
    assert sum(Decimal(r["gross_amount"]) for r in headers) == 0
    assert sum(Decimal(r["net_amount"]) for r in items) == 0
    assert all(Decimal(r["quantity"]) > 0 for r in items)


def test_register_supplier_id_replaces_the_vat_id_in_both_files():
    from invoice_agent.suppliers import Supplier, SupplierRegister

    inv = make_invoice(3).invoice
    register = SupplierRegister([Supplier("S-1001", inv.supplier.name, inv.supplier.vat_id)])
    options = ExportOptions(register=register)
    assert header_row(inv, options)["supplier_id"] == "S-1001"
    assert {row["supplier_id"] for row in item_rows(inv, options)} == {"S-1001"}
    # Unknown supplier: falls back to the VAT id instead of inventing an id.
    other = make_invoice(4).invoice
    if other.supplier.vat_id != inv.supplier.vat_id:
        assert header_row(other, options)["supplier_id"] == other.supplier.vat_id


def test_po_number_is_the_last_header_column():
    inv = make_invoice(3).invoice
    assert HEADER_COLUMNS[-1] == "po_number"
    assert header_row(inv)["po_number"] == ""
    assert header_row(inv.model_copy(update={"po_number": "PO-4500001"}))["po_number"] == (
        "PO-4500001"
    )
    # supplier-controlled text, so it cannot start a formula either
    assert header_row(inv.model_copy(update={"po_number": "=HYPERLINK(1)"}))["po_number"] == (
        "'=HYPERLINK(1)"
    )
