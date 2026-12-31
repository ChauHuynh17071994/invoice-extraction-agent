import json
from pathlib import Path

from invoice_agent.cli import main
from invoice_agent.synth import generate


def test_extract_single_pdf_prints_json(tmp_path, capsys):
    [item] = generate(tmp_path, 1, start_seed=3)
    assert main(["extract", str(tmp_path / f"{item.id}.pdf")]) == 0
    record = json.loads(capsys.readouterr().out)
    assert record["ok"] is True
    assert record["needs_review"] is False
    assert record["invoice"] == item.invoice.to_json_dict()


def test_extract_folder_writes_one_json_per_file(tmp_path, capsys):
    items = generate(tmp_path / "in", 3)
    (tmp_path / "in" / "broken.txt").write_text("not an invoice\n", encoding="utf-8")
    queue = tmp_path / "review.jsonl"

    code = main(
        [
            "extract",
            str(tmp_path / "in"),
            "--out",
            str(tmp_path / "out"),
            "--review-queue",
            str(queue),
        ]
    )

    assert code == 1  # the broken file fails, the PDFs still get extracted
    for item in items:
        record = json.loads((tmp_path / "out" / f"{item.id}.json").read_text())
        assert record["invoice"]["invoice_number"] == item.invoice.invoice_number
    broken = json.loads((tmp_path / "out" / "broken.json").read_text())
    assert broken["ok"] is False and "schema errors" in broken["error"]
    err = capsys.readouterr().err
    assert "3/4 extracted" in err and "FAILED  broken.txt" in err
    assert not queue.exists()


def test_missing_path_is_a_usage_error(tmp_path, capsys):
    assert main(["extract", str(tmp_path / "nope.pdf")]) == 2
    assert "does not exist" in capsys.readouterr().err


def test_no_command_prints_help(capsys):
    assert main([]) == 0
    assert "extract" in capsys.readouterr().out


def test_generate_eval_set_writes_pdfs_truth_and_manifest(tmp_path, capsys):
    assert main(["generate", str(tmp_path), "--eval-set"]) == 0
    manifest = json.loads((tmp_path / "manifest.json").read_text())
    assert len(manifest) == 30
    assert len(list(tmp_path.glob("*.pdf"))) == 30
    assert (tmp_path / "hard-016.json").exists()
    assert "wrote 30 invoices" in capsys.readouterr().err


def _extract_to(tmp_path, count=3):
    items = generate(tmp_path / "in", count)
    (tmp_path / "in" / "broken.txt").write_text("not an invoice\n", encoding="utf-8")
    main(["extract", str(tmp_path / "in"), "--out", str(tmp_path / "out")])
    return items


def test_export_csv_writes_headers_and_items_and_skips_failures(tmp_path, capsys):
    items = _extract_to(tmp_path)
    code = main(
        [
            "export-csv",
            str(tmp_path / "out"),
            "--csv-out",
            str(tmp_path / "erp"),
            "--company",
            "FI01",
            "--tax-code",
            "25.5=FI-STD",
        ]
    )
    assert code == 0
    err = capsys.readouterr().err
    assert "skipped broken.txt (extraction failed)" in err
    assert f"exported {len(items)} invoices" in err
    head = (tmp_path / "erp" / "supplier_invoices.csv").read_text(encoding="utf-8-sig")
    lines = head.splitlines()
    assert lines[0].startswith("company;supplier_id;supplier_name;document_type;invoice_no")
    assert len(lines) == 1 + len(items)
    assert all(line.startswith("FI01;") for line in lines[1:])
    item_csv = (tmp_path / "erp" / "supplier_invoice_items.csv").read_text(encoding="utf-8-sig")
    expected_lines = sum(len(i.invoice.line_items) for i in items)
    assert len(item_csv.splitlines()) == 1 + expected_lines


def test_export_csv_skips_review_flagged_records_unless_asked(tmp_path, capsys):
    _extract_to(tmp_path, count=2)
    record_path = sorted((tmp_path / "out").glob("inv-*.json"))[0]
    record = json.loads(record_path.read_text(encoding="utf-8"))
    record["needs_review"] = True
    record_path.write_text(json.dumps(record), encoding="utf-8")

    main(["export-csv", str(tmp_path / "out"), "--csv-out", str(tmp_path / "a")])
    assert "(needs review)" in capsys.readouterr().err
    main(
        ["export-csv", str(tmp_path / "out"), "--csv-out", str(tmp_path / "b"), "--include-review"]
    )
    assert "exported 2 invoices" in capsys.readouterr().err


def test_export_csv_rejects_bad_tax_code_and_missing_path(tmp_path, capsys):
    assert main(["export-csv", str(tmp_path / "nope")]) == 2
    (tmp_path / "empty").mkdir()
    assert main(["export-csv", str(tmp_path / "empty"), "--tax-code", "25.5"]) == 2
    assert "RATE=CODE" in capsys.readouterr().err


def test_unreadable_pdfs_fail_alone_and_the_rest_of_the_folder_is_extracted(tmp_path, capsys):
    from pypdf import PdfWriter

    [item] = generate(tmp_path / "in", 1)
    (tmp_path / "in" / "a-corrupt.pdf").write_bytes(b"garbage")
    scan = PdfWriter()
    scan.add_blank_page(width=200, height=200)
    scan.write(tmp_path / "in" / "b-scan.pdf")

    assert main(["extract", str(tmp_path / "in"), "--out", str(tmp_path / "out")]) == 1

    assert "1/3 extracted" in capsys.readouterr().err
    records = {p.stem: json.loads(p.read_text()) for p in (tmp_path / "out").glob("*.json")}
    assert "not a readable PDF" in records["a-corrupt"]["error"]
    assert "no extractable text" in records["b-scan"]["error"]
    assert records[item.id]["ok"] is True


def test_export_csv_holds_back_duplicates(tmp_path, capsys):
    _extract_to(tmp_path, count=2)
    out = tmp_path / "out"
    record = json.loads((out / "inv-001.json").read_text(encoding="utf-8"))
    record["source"] = "resent.pdf"
    (out / "resent.json").write_text(json.dumps(record), encoding="utf-8")

    assert main(["export-csv", str(out), "--csv-out", str(tmp_path / "erp")]) == 0

    err = capsys.readouterr().err
    assert "skipped resent.pdf (duplicate of inv-001.pdf)" in err
    assert "exported 2 invoices" in err


def test_export_csv_ledger_skips_invoices_from_an_earlier_run(tmp_path, capsys):
    _extract_to(tmp_path, count=2)
    argv = ["export-csv", str(tmp_path / "out"), "--ledger", str(tmp_path / "ledger.jsonl")]
    main([*argv, "--csv-out", str(tmp_path / "monday")])
    assert "exported 2 invoices" in capsys.readouterr().err
    main([*argv, "--csv-out", str(tmp_path / "tuesday")])
    err = capsys.readouterr().err
    assert "exported 0 invoices" in err and "duplicate of inv-001.pdf" in err


def _register_for(items, tmp_path, skip_iban_of=None):
    rows = ["supplier_id;name;vat_id;ibans"]
    for n, item in enumerate(items):
        inv = item.invoice
        iban = "" if item.id == skip_iban_of else inv.iban
        rows.append(f"S-{n};{inv.supplier.name};{inv.supplier.vat_id};{iban}")
    path = tmp_path / "suppliers.csv"
    path.write_text("\n".join(rows) + "\n", encoding="utf-8")
    return path


def test_extract_with_supplier_register_reviews_unknown_bank_account(tmp_path, capsys):
    items = generate(tmp_path / "in", 2)
    register = _register_for(items, tmp_path)
    # The second supplier's account on file is a different, valid IBAN.
    text = register.read_text(encoding="utf-8").replace(items[1].invoice.iban, "FI3715903000000103")
    register.write_text(text, encoding="utf-8")
    queue = tmp_path / "review.jsonl"
    args = ["extract", str(tmp_path / "in"), "--out", str(tmp_path / "out")]
    assert main([*args, "--suppliers", str(register), "--review-queue", str(queue)]) == 0

    good = json.loads((tmp_path / "out" / f"{items[0].id}.json").read_text())
    redirected = json.loads((tmp_path / "out" / f"{items[1].id}.json").read_text())
    assert good["ok"] and not good["needs_review"]
    assert not redirected["ok"] and redirected["needs_review"]
    assert redirected["confidence"]["iban"] == 0.2
    assert any("not on file" in issue for issue in redirected["issues"])
    assert [e["source"] for e in map(json.loads, queue.read_text().splitlines())] == [
        f"{items[1].id}.pdf"
    ]


def test_unreadable_supplier_register_is_a_usage_error(tmp_path, capsys):
    generate(tmp_path / "in", 1)
    bad = tmp_path / "suppliers.csv"
    bad.write_text("name;vat_id\nA;FI1\n", encoding="utf-8")
    assert main(["extract", str(tmp_path / "in"), "--suppliers", str(bad)]) == 2
    assert "missing column" in capsys.readouterr().err


def test_export_csv_with_register_uses_erp_ids_and_skips_unknown_suppliers(tmp_path, capsys):
    import csv

    items = generate(tmp_path / "in", 3)
    assert main(["extract", str(tmp_path / "in"), "--out", str(tmp_path / "out")]) == 0
    known = [i for i in items if i.invoice.supplier.vat_id != items[2].invoice.supplier.vat_id]
    rows = ["supplier_id;name;vat_id;ibans"] + [
        f"S-{n};{i.invoice.supplier.name};{i.invoice.supplier.vat_id};" for n, i in enumerate(known)
    ]
    register = tmp_path / "suppliers.csv"
    register.write_text("\n".join(rows) + "\n", encoding="utf-8")

    args = ["export-csv", str(tmp_path / "out"), "--csv-out", str(tmp_path / "erp")]
    assert main([*args, "--suppliers", str(register)]) == 0
    with (tmp_path / "erp" / "supplier_invoices.csv").open(encoding="utf-8-sig") as fh:
        exported = list(csv.DictReader(fh, delimiter=";"))
    assert [r["invoice_no"] for r in exported] == [i.invoice.invoice_number for i in known]
    assert all(r["supplier_id"].startswith("S-") for r in exported)
    assert f"{items[2].id}.pdf (supplier not in the register)" in capsys.readouterr().err


def test_extract_writes_a_batch_summary_that_export_ignores(tmp_path, capsys):
    items = generate(tmp_path / "in", 3)
    (tmp_path / "in" / "broken.txt").write_text("not an invoice\n", encoding="utf-8")
    register = tmp_path / "suppliers.csv"
    first = items[0].invoice.supplier
    register.write_text(f"supplier_id;name;vat_id;ibans\nS-1;{first.name};{first.vat_id};\n")
    out = tmp_path / "out"
    main(["extract", str(tmp_path / "in"), "--out", str(out), "--suppliers", str(register)])

    summary = json.loads((out / "_summary.json").read_text())
    assert summary["files"] == 4 and summary["failed_files"] == ["broken.txt"]
    assert summary["ok"] + summary["needs_review"] + summary["failed"] == 4
    # Supplier 1 has no account on file, the others are unknown: all three need review.
    assert summary["needs_review"] == 3 and summary["review_fields"]
    assert "need review, mostly:" in capsys.readouterr().err

    main(["export-csv", str(out), "--csv-out", str(tmp_path / "erp"), "--include-review"])
    assert "?" not in capsys.readouterr().err  # the summary is not read as a record


def _po_text_files(tmp_path):
    """Two invoices as text with a PO number; the second bills its first line too dear."""
    from invoice_agent.pdf_text import pdf_to_text

    items = generate(tmp_path / "pdf", 2)
    folder = tmp_path / "in"
    folder.mkdir()
    rows = ["po_number;supplier_vat_id;currency;description;quantity;unit_price"]
    for n, item in enumerate(items):
        inv = item.invoice
        text = pdf_to_text(tmp_path / "pdf" / f"{item.id}.pdf").text
        (folder / f"{item.id}.txt").write_text(f"{text}\nPO number: PO-{n}\n", encoding="utf-8")
        for line in inv.line_items:
            price = line.unit_price - 1 if n == 1 and line is inv.line_items[0] else line.unit_price
            rows.append(
                f"PO-{n};{inv.supplier.vat_id};{inv.currency};{line.description};"
                f"{line.quantity};{price}"
            )
    orders = tmp_path / "orders.csv"
    orders.write_text("\n".join(rows) + "\n", encoding="utf-8")
    return items, folder, orders


def test_extract_with_purchase_orders_reviews_a_price_above_the_order(tmp_path, capsys):
    items, folder, orders = _po_text_files(tmp_path)
    out = tmp_path / "out"
    assert main(["extract", str(folder), "--out", str(out), "--purchase-orders", str(orders)]) == 0
    good = json.loads((out / f"{items[0].id}.json").read_text())
    dear = json.loads((out / f"{items[1].id}.json").read_text())
    assert good["invoice"]["po_number"] == "PO-0"
    assert good["ok"] and not good["needs_review"]
    assert good["confidence"]["po_number"] == 1.0
    assert not dear["ok"] and dear["needs_review"]
    assert dear["confidence"]["line_items.0"] == 0.2
    assert any("above the ordered" in issue for issue in dear["issues"])


def test_unreadable_purchase_orders_are_a_usage_error(tmp_path, capsys):
    generate(tmp_path / "in", 1)
    bad = tmp_path / "orders.csv"
    bad.write_text("po_number;description\nPO-1;Desk\n", encoding="utf-8")
    assert main(["extract", str(tmp_path / "in"), "--purchase-orders", str(bad)]) == 2
    assert "purchase orders are missing column" in capsys.readouterr().err


def test_po_ledger_catches_an_order_billed_a_second_time(tmp_path, capsys):
    folder, orders, ledger = tmp_path / "in", tmp_path / "orders.csv", tmp_path / "billed.jsonl"
    assert main(["generate", str(folder), "--count", "2", "--purchase-orders", str(orders)]) == 0
    first = ["extract", str(folder), "--out", str(tmp_path / "out1")]
    assert main([*first, "--purchase-orders", str(orders), "--po-ledger", str(ledger)]) == 0
    export = ["export-csv", str(tmp_path / "out1"), "--csv-out", str(tmp_path / "erp")]
    assert main([*export, "--po-ledger", str(ledger)]) == 0
    assert ledger.read_text().count("\n") >= 2

    # The same invoices (say, resent with new numbers) now bill the orders a second time.
    again = ["extract", str(folder), "--out", str(tmp_path / "out2")]
    assert main([*again, "--purchase-orders", str(orders), "--po-ledger", str(ledger)]) == 0
    summary = json.loads((tmp_path / "out2" / "_summary.json").read_text())
    assert summary["needs_review"] == 2
    record = json.loads((tmp_path / "out2" / "inv-001.json").read_text())
    assert any("on earlier invoices" in issue for issue in record["issues"])


def test_po_ledger_without_purchase_orders_is_a_usage_error(tmp_path, capsys):
    generate(tmp_path / "in", 1)
    args = ["extract", str(tmp_path / "in"), "--po-ledger", str(tmp_path / "b.jsonl")]
    assert main(args) == 2
    assert "--po-ledger needs --purchase-orders" in capsys.readouterr().err


def _receipts(orders_csv: Path, short: int | None = None) -> str:
    """Everything ordered was received, except order number ``short`` (nothing arrived)."""
    from invoice_agent.purchase_orders import PurchaseOrderRegister

    rows = ["po_number;description;quantity"]
    for n, order in enumerate(PurchaseOrderRegister.load(orders_csv).orders.values()):
        if n != short:
            rows += [f"{order.po_number};{ln.description};{ln.quantity}" for ln in order.lines]
    return "\n".join(rows) + "\n"


def test_goods_receipts_hold_an_invoice_for_goods_not_received(tmp_path, capsys):
    folder, orders = tmp_path / "in", tmp_path / "orders.csv"
    assert main(["generate", str(folder), "--count", "2", "--purchase-orders", str(orders)]) == 0
    receipts = tmp_path / "grn.csv"
    receipts.write_text(_receipts(orders, short=1), encoding="utf-8")
    out = tmp_path / "out"
    args = ["extract", str(folder), "--out", str(out), "--purchase-orders", str(orders)]
    assert main([*args, "--goods-receipts", str(receipts)]) == 0
    assert not json.loads((out / "inv-001.json").read_text())["needs_review"]
    held = json.loads((out / "inv-002.json").read_text())
    assert held["needs_review"] and not held["ok"]
    assert any("nothing received on the order" in issue for issue in held["issues"])


def test_goods_receipts_need_purchase_orders_and_a_readable_file(tmp_path, capsys):
    generate(tmp_path / "in", 1)
    grn = tmp_path / "grn.csv"
    grn.write_text("po_number;quantity\nPO-1;1\n", encoding="utf-8")
    assert main(["extract", str(tmp_path / "in"), "--goods-receipts", str(grn)]) == 2
    assert "--goods-receipts needs --purchase-orders" in capsys.readouterr().err
    orders = tmp_path / "orders.csv"
    orders.write_text(
        "po_number;supplier_vat_id;description;quantity;unit_price\nPO-1;FI1;Desk;1;1\n"
    )
    args = ["extract", str(tmp_path / "in"), "--purchase-orders", str(orders)]
    assert main([*args, "--goods-receipts", str(grn)]) == 2
    assert "goods receipts are missing column(s): description" in capsys.readouterr().err


def test_pay_writes_a_proposal_and_a_bank_file_and_never_pays_twice(tmp_path, capsys):
    import xml.etree.ElementTree as ET
    from datetime import timedelta

    from invoice_agent.sepa import NAMESPACE

    items = generate(tmp_path / "in", 6)
    assert main(["extract", str(tmp_path / "in"), "--out", str(tmp_path / "out")]) == 0
    latest_due = max(it.invoice.due_date for it in items)
    run = (latest_due - timedelta(days=3)).isoformat()  # every invoice is due or overdue
    args = ["pay", str(tmp_path / "out"), "--out", str(tmp_path / "pay"), "--run-date", run]
    bank = ["--debtor-name", "Kide Logistics Ltd", "--debtor-iban", "FI2112345600000785"]
    ledger = ["--payment-ledger", str(tmp_path / "paid.jsonl")]
    capsys.readouterr()

    assert main(args) == 0  # dry run: proposal only
    summary = json.loads(capsys.readouterr().out)
    assert summary["pay"] == 6 and "bank_file" not in summary
    assert not (tmp_path / "pay" / "pain001.xml").exists()

    assert main(args + bank + ledger) == 0
    summary = json.loads(capsys.readouterr().out)
    doc = ET.parse(summary["bank_file"]).getroot()
    ns = {"p": NAMESPACE}
    assert doc.findtext(".//p:GrpHdr/p:NbOfTxs", namespaces=ns) == "6"
    assert doc.findtext(".//p:GrpHdr/p:CtrlSum", namespaces=ns) == summary["total"]
    rows = (tmp_path / "pay" / "payment_proposal.csv").read_text(encoding="utf-8").splitlines()
    assert len(rows) == 7
    paid = [json.loads(x) for x in (tmp_path / "paid.jsonl").read_text().splitlines()]
    sent = {e.text for e in doc.findall(".//p:PmtId/p:EndToEndId", ns)}
    assert {row["end_to_end"] for row in paid} == sent

    assert main(args + bank + ledger) == 0  # the same records again: all held
    again = json.loads(capsys.readouterr().out)
    assert (again["pay"], again["hold"]) == (0, 6)


def test_pay_rejects_a_bad_debtor_iban_and_skips_review(tmp_path, capsys):
    generate(tmp_path / "in", 1)
    main(["extract", str(tmp_path / "in"), "--out", str(tmp_path / "out")])
    record_path = next((tmp_path / "out").glob("inv-*.json"))
    record = json.loads(record_path.read_text(encoding="utf-8"))
    record["needs_review"] = True
    record_path.write_text(json.dumps(record), encoding="utf-8")
    capsys.readouterr()
    bad = ["pay", str(tmp_path / "out"), "--debtor-iban", "FI0012345600000785"]
    assert main(bad) == 2
    assert "debtor IBAN" in capsys.readouterr().err
    assert main(["pay", str(tmp_path / "out"), "--out", str(tmp_path / "pay")]) == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out)["skipped"] == 1
    assert "needs review" in captured.err


def _paid_run(tmp_path, capsys, count=4):
    from datetime import timedelta

    items = generate(tmp_path / "in", count)
    assert main(["extract", str(tmp_path / "in"), "--out", str(tmp_path / "out")]) == 0
    run = (max(it.invoice.due_date for it in items) - timedelta(days=3)).isoformat()
    ledger = tmp_path / "paid.jsonl"
    args = ["pay", str(tmp_path / "out"), "--out", str(tmp_path / "pay"), "--run-date", run]
    args += ["--debtor-iban", "FI2112345600000785", "--payment-ledger", str(ledger)]
    assert main(args) == 0
    capsys.readouterr()
    return args, tmp_path / "pay" / "pain001.xml", ledger


def test_reconcile_clears_booked_payments_and_releases_returns(tmp_path, capsys):
    from invoice_agent.bank_sim import simulate_statement, statement_xml
    from invoice_agent.sepa import read_pain001

    pay, pain, ledger = _paid_run(tmp_path, capsys)
    sent = read_pain001(pain.read_bytes())
    returned = sent[0].end_to_end
    stmt = simulate_statement(sent, "FI2112345600000785", {returned: "return"})
    camt = tmp_path / "camt053.xml"
    camt.write_bytes(statement_xml(stmt))

    rec = ["reconcile", str(pain), str(camt), "--out", str(tmp_path / "rec")]
    assert main([*rec, "--payment-ledger", str(ledger), "--fail-on-open"]) == 1
    captured = capsys.readouterr()
    summary = json.loads(captured.out)
    assert (summary["cleared"], summary["returned"], summary["released"]) == (len(sent) - 1, 1, 1)
    assert f"returned: {returned} AC04: closed account" in captured.err
    rows = (tmp_path / "rec" / "reconciliation.csv").read_text(encoding="utf-8").splitlines()
    assert len(rows) == len(sent) + 1

    assert main([*pay, "--out", str(tmp_path / "pay2")]) == 0  # next run pays the return again
    again = json.loads(capsys.readouterr().out)
    assert again["pay"] == 1


def test_reconcile_rejects_files_it_cannot_read(tmp_path, capsys):
    bad = tmp_path / "x.xml"
    bad.write_text("<Document/>")
    assert main(["reconcile", str(bad), str(bad)]) == 2
    assert "not a pain.001" in capsys.readouterr().err
    assert main(["reconcile", str(tmp_path / "missing.xml"), str(bad)]) == 2


def test_simulate_bank_seeds_hazards_by_transfer_number(tmp_path, capsys):
    _, pain, _ = _paid_run(tmp_path, capsys)
    camt = tmp_path / "bank" / "camt053.xml"
    sim = ["simulate-bank", str(pain), "--account", "FI2112345600000785", "--out", str(camt)]
    assert (
        main([*sim, "--hazard", "1=missing", "--hazard", "2=short", "--extra-debit", "9.90"]) == 0
    )
    assert json.loads(capsys.readouterr().out)["hazards"] == 2
    assert main(["reconcile", str(pain), str(camt), "--out", str(tmp_path / "rec")]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert (summary["not booked"], summary["amount differs"], summary["unknown debit"]) == (1, 1, 1)
    assert "released" not in summary


def test_simulate_bank_rejects_bad_hazards(tmp_path, capsys):
    _, pain, _ = _paid_run(tmp_path, capsys)
    sim = ["simulate-bank", str(pain), "--account", "FI2112345600000785"]
    assert main([*sim, "--hazard", "1=explode"]) == 2
    assert main([*sim, "--hazard", "99=return"]) == 2
    assert "transfers" in capsys.readouterr().err
