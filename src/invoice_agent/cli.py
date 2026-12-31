"""Command line entry point.

    invoice-agent extract invoice.pdf                     # JSON to stdout
    invoice-agent extract invoices/ --out out/            # one JSON per PDF
    invoice-agent extract invoices/ --extractor claude    # needs ANTHROPIC_API_KEY
    invoice-agent export-csv out/ --csv-out erp/          # IFS-style header + item CSV
    invoice-agent eval-po                                 # measure the purchase order match
    invoice-agent pay out/ --debtor-iban FI21...          # payment proposal + SEPA pain.001
    invoice-agent eval-pay                                # measure the payment proposal
    invoice-agent reconcile pain001.xml camt053.xml       # match the run with the statement
    invoice-agent eval-reconcile                          # measure bank reconciliation

``.txt`` files are accepted too (already-extracted invoice text).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from . import __version__
from .extractors import Extractor, RegexExtractor
from .goods_receipts import GoodsReceiptError, GoodsReceiptRegister
from .pdf_text import pdf_to_text
from .pipeline import MAX_RETRIES
from .purchase_orders import BilledLedger, PurchaseOrderError, PurchaseOrderRegister
from .review import ReviewQueue
from .service import build_record, failed_record, summarise
from .suppliers import RegisterError, SupplierRegister

SUFFIXES = (".pdf", ".txt")
SUMMARY_FILE = "_summary.json"
"""Written next to the records; the leading underscore keeps it out of ``load_records``."""


def make_extractor(name: str, model: str | None = None) -> Extractor:
    if name == "regex":
        return RegexExtractor()
    if name == "claude":
        from .claude_extractor import ClaudeExtractor

        return ClaudeExtractor(model=model)
    raise ValueError(f"unknown extractor {name!r}")


def read_text(path: Path) -> str:
    if path.suffix.lower() == ".txt":
        return path.read_text(encoding="utf-8")
    return pdf_to_text(path).text


def collect(target: Path) -> list[Path]:
    if target.is_dir():
        return sorted(p for p in target.iterdir() if p.suffix.lower() in SUFFIXES)
    return [target]


def extract_file(
    path: Path,
    extractor: Extractor,
    max_retries: int = MAX_RETRIES,
    queue: ReviewQueue | None = None,
    register: SupplierRegister | None = None,
    orders: PurchaseOrderRegister | None = None,
    billed: BilledLedger | None = None,
    receipts: GoodsReceiptRegister | None = None,
) -> dict[str, Any]:
    """One record per file; an unreadable file is a failed record, not a crash of the batch."""
    try:
        text = read_text(path)
    except (ValueError, OSError) as exc:  # corrupt, encrypted, scanned, not UTF-8, no permission
        return failed_record(path.name, extractor, str(exc))
    return build_record(
        path.name, text, extractor, max_retries, queue, register, orders, billed, receipts
    )


def _cmd_extract(args: argparse.Namespace) -> int:
    target = Path(args.path)
    if not target.exists():
        print(f"error: {target} does not exist", file=sys.stderr)
        return 2
    files = collect(target)
    try:
        register = SupplierRegister.load(args.suppliers) if args.suppliers else None
    except (OSError, RegisterError) as exc:
        print(f"error: supplier register: {exc}", file=sys.stderr)
        return 2
    try:
        orders = PurchaseOrderRegister.load(args.purchase_orders) if args.purchase_orders else None
    except (OSError, PurchaseOrderError) as exc:
        print(f"error: purchase orders: {exc}", file=sys.stderr)
        return 2
    if args.po_ledger and orders is None:
        print("error: --po-ledger needs --purchase-orders", file=sys.stderr)
        return 2
    if args.goods_receipts and orders is None:
        print("error: --goods-receipts needs --purchase-orders", file=sys.stderr)
        return 2
    try:
        receipts = GoodsReceiptRegister.load(args.goods_receipts) if args.goods_receipts else None
    except (OSError, GoodsReceiptError) as exc:
        print(f"error: goods receipts: {exc}", file=sys.stderr)
        return 2
    billed = BilledLedger(args.po_ledger) if args.po_ledger else None
    extractor = make_extractor(args.extractor, args.model)
    queue = ReviewQueue(Path(args.review_queue)) if args.review_queue else None
    out_dir = Path(args.out) if args.out else None
    records = []
    for path in files:
        record = extract_file(
            path, extractor, args.max_retries, queue, register, orders, billed, receipts
        )
        records.append(record)
        rendered = json.dumps(record, indent=2, ensure_ascii=False)
        if out_dir:
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / f"{path.stem}.json").write_text(rendered + "\n", encoding="utf-8")
            status = (
                "FAILED" if "error" in record else ("REVIEW" if record["needs_review"] else "ok")
            )
            print(f"{status:7} {path.name}", file=sys.stderr)
        else:
            print(rendered)
    summary = summarise(records)
    if out_dir:
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / SUMMARY_FILE).write_text(json.dumps(summary, indent=2) + "\n", "utf-8")
        done = summary["files"] - summary["failed"]
        print(f"{done}/{summary['files']} extracted into {out_dir}", file=sys.stderr)
        if summary["review_fields"]:
            reasons = ", ".join(f"{k} ({v})" for k, v in summary["review_fields"].items())
            print(f"{summary['needs_review']} need review, mostly: {reasons}", file=sys.stderr)
    return 1 if summary["failed"] else 0


def _cmd_generate(args: argparse.Namespace) -> int:
    from .synth import (
        eval_set,
        goods_receipts,
        make_credit_note,
        make_invoice,
        purchase_orders,
        supplier_register,
        with_payment_terms,
        with_purchase_orders,
        write_items,
    )

    if args.eval_set:
        items = eval_set()
    else:
        make = make_credit_note if args.credit_notes else make_invoice
        items = [make(s) for s in range(args.start_seed, args.start_seed + args.count)]
    if args.goods_receipts and not args.purchase_orders:
        print("error: --goods-receipts needs --purchase-orders", file=sys.stderr)
        return 2
    if args.purchase_orders:
        items = with_purchase_orders(items)
    if args.payment_terms:
        items = with_payment_terms(items)
    out = write_items(args.out, items)
    print(f"wrote {len(items)} invoices (PDF + ground-truth JSON) to {out}", file=sys.stderr)
    if args.supplier_register:
        register = supplier_register(items)
        path = Path(args.supplier_register)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(register.to_csv(), encoding="utf-8")
        print(f"wrote a register of {len(register)} suppliers to {path}", file=sys.stderr)
    if args.purchase_orders:
        orders = purchase_orders(items)
        path = Path(args.purchase_orders)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(orders.to_csv(), encoding="utf-8")
        print(f"wrote {len(orders)} matching purchase orders to {path}", file=sys.stderr)
    if args.goods_receipts:
        receipts = goods_receipts(items)
        path = Path(args.goods_receipts)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(receipts.to_csv(), encoding="utf-8")
        print(f"wrote {len(receipts)} goods receipt lines to {path}", file=sys.stderr)
    return 0


def _cmd_eval(args: argparse.Namespace) -> int:
    from .evaluate import run_eval, to_markdown, write_report

    report = run_eval(make_extractor(args.extractor, args.model), max_retries=args.max_retries)
    json_path, md_path = write_report(report, args.out)
    print(to_markdown(report))
    print(f"reports: {json_path}, {md_path}", file=sys.stderr)
    failures = []
    for group, key, floor in (
        ("overall", "field_accuracy", args.min_field_accuracy),
        ("clean", "exact_match_rate", args.min_clean_exact),
    ):
        if floor is None:
            continue
        stats = report["overall"] if group == "overall" else report["by_variant"].get(group, {})
        value = stats.get(key, 0.0)
        if value < floor:
            failures.append(f"{group} {key} {value:.3f} < {floor}")
    for failure in failures:
        print(f"GATE FAILED: {failure}", file=sys.stderr)
    return 1 if failures else 0


def _cmd_eval_review(args: argparse.Namespace) -> int:
    from .evaluate_review import held_out, run_review_eval, to_markdown, write_report

    items = held_out(args.held_out) if args.held_out else None
    report = run_review_eval(items, register=args.suppliers)
    json_path, md_path = write_report(report, args.out)
    print(to_markdown(report))
    print(f"reports: {json_path}, {md_path}", file=sys.stderr)
    failures = []
    if args.min_detection is not None and report["detection_rate"] < args.min_detection:
        failures.append(f"detection rate {report['detection_rate']:.3f} < {args.min_detection}")
    if args.max_false_alarms is not None and report["false_alarm_rate"] > args.max_false_alarms:
        failures.append(
            f"false alarm rate {report['false_alarm_rate']:.3f} > {args.max_false_alarms}"
        )
    for failure in failures:
        print(f"GATE FAILED: {failure}", file=sys.stderr)
    return 1 if failures else 0


def _cmd_eval_po(args: argparse.Namespace) -> int:
    from .evaluate_po import run_po_eval, to_markdown, write_report
    from .evaluate_review import held_out

    items = held_out(args.held_out) if args.held_out else None
    report = run_po_eval(items, goods_receipts_on=args.goods_receipts)
    json_path, md_path = write_report(report, args.out)
    print(to_markdown(report))
    print(f"reports: {json_path}, {md_path}", file=sys.stderr)
    failures = []
    if args.min_detection is not None and report["detection_rate"] < args.min_detection:
        failures.append(f"detection rate {report['detection_rate']:.3f} < {args.min_detection}")
    if args.max_false_alarms is not None and report["false_alarm_rate"] > args.max_false_alarms:
        failures.append(
            f"false alarm rate {report['false_alarm_rate']:.3f} > {args.max_false_alarms}"
        )
    for failure in failures:
        print(f"GATE FAILED: {failure}", file=sys.stderr)
    return 1 if failures else 0


def _cmd_eval_pay(args: argparse.Namespace) -> int:
    from .evaluate_pay import run_pay_eval, to_markdown, write_report
    from .evaluate_review import held_out

    report = run_pay_eval(held_out(args.held_out) if args.held_out else None)
    json_path, md_path = write_report(report, args.out)
    print(to_markdown(report))
    print(f"reports: {json_path}, {md_path}", file=sys.stderr)
    failures = []
    if args.max_wrong is not None and report["wrong"] > args.max_wrong:
        failures.append(f"{report['wrong']} wrong payments > {args.max_wrong}")
    if args.min_agreement is not None and report["agreement"] < args.min_agreement:
        failures.append(f"agreement {report['agreement']:.3f} < {args.min_agreement}")
    hazard_wrong = sum(row["wrong"] for row in report["hazards"].values())
    if args.max_wrong is not None and hazard_wrong > args.max_wrong:
        failures.append(f"{hazard_wrong} wrong payments in the hazards > {args.max_wrong}")
    for failure in failures:
        print(f"GATE FAILED: {failure}", file=sys.stderr)
    return 1 if failures else 0


def _cmd_eval_reconcile(args: argparse.Namespace) -> int:
    from .evaluate_reconcile import run_reconcile_eval, to_markdown, write_report
    from .evaluate_review import held_out

    report = run_reconcile_eval(held_out(args.held_out) if args.held_out else None)
    json_path, md_path = write_report(report, args.out)
    print(to_markdown(report))
    print(f"reports: {json_path}, {md_path}", file=sys.stderr)
    failures = []
    if args.max_false_clears is not None and report["false_clears"] > args.max_false_clears:
        failures.append(f"{report['false_clears']} false clears > {args.max_false_clears}")
    if args.min_accuracy is not None and report["accuracy"] < args.min_accuracy:
        failures.append(f"accuracy {report['accuracy']:.3f} < {args.min_accuracy}")
    if args.min_accuracy is not None and report["ledger_correct"] < report["ledger_checked"]:
        failures.append(
            f"ledger wrong for {report['ledger_checked'] - report['ledger_correct']} documents"
        )
    for failure in failures:
        print(f"GATE FAILED: {failure}", file=sys.stderr)
    return 1 if failures else 0


def _cmd_review(args: argparse.Namespace) -> int:
    from .decisions import ReviewDesk, ReviewError

    desk = ReviewDesk(args.queue)
    if args.action == "list":
        pending = desk.pending()
        for entry in pending:
            print(f"{entry['id']}  {entry['source']}: check {', '.join(entry['low_confidence'])}")
            for issue in entry["issues"]:
                print(f"    {issue}")
        print(f"{len(pending)} waiting for review", file=sys.stderr)
        return 0
    try:
        if args.action == "reject":
            desk.reject(args.source, args.reason)
            print(f"rejected {args.source}", file=sys.stderr)
            return 0
        corrections = {}
        for pair in args.set:
            field, sep, value = pair.partition("=")
            if not sep or not field:
                raise ReviewError(f"--set expects FIELD=VALUE, got {pair!r}")
            corrections[field] = value
        path = desk.approve(args.source, args.out, corrections)
    except ReviewError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(f"approved {args.source} -> {path}", file=sys.stderr)
    return 0


def load_records(target: Path) -> list[dict[str, Any]]:
    """Extraction records written by ``extract --out`` (a folder or single JSON files)."""
    if target.is_dir():
        paths = sorted(p for p in target.glob("*.json") if not p.name.startswith("_"))
    else:
        paths = [target]
    return [json.loads(p.read_text(encoding="utf-8")) for p in paths]


def _cmd_export_csv(args: argparse.Namespace) -> int:
    from .duplicates import DuplicateFilter
    from .export import ExportOptions, write_csv
    from .schema import Invoice

    target = Path(args.path)
    if not target.exists():
        print(f"error: {target} does not exist", file=sys.stderr)
        return 2
    tax_codes = {}
    for pair in args.tax_code:
        rate, sep, code = pair.partition("=")
        if not sep or not rate or not code:
            print(f"error: --tax-code expects RATE=CODE, got {pair!r}", file=sys.stderr)
            return 2
        tax_codes[rate] = code
    try:
        register = SupplierRegister.load(args.suppliers) if args.suppliers else None
    except (OSError, RegisterError) as exc:
        print(f"error: supplier register: {exc}", file=sys.stderr)
        return 2
    invoices, skipped, seen = [], [], DuplicateFilter(args.ledger)
    billed = BilledLedger(args.po_ledger) if args.po_ledger else None
    for record in load_records(target):
        source = record.get("source", "?")
        if "invoice" not in record:
            skipped.append(f"{source} (extraction failed)")
        elif not record.get("ok", False):
            skipped.append(f"{source} (validation errors)")
        elif record.get("needs_review") and not args.include_review:
            skipped.append(f"{source} (needs review)")
        else:
            invoice = Invoice.model_validate(record["invoice"])
            if register and not register.find(invoice.supplier.vat_id, invoice.supplier.name):
                skipped.append(f"{source} (supplier not in the register)")
            elif first := seen.check(invoice, source):
                skipped.append(f"{source} (duplicate of {first})")
            else:
                invoices.append(invoice)
                if billed is not None:
                    billed.record(invoice, source)
    options = ExportOptions(
        company=args.company, delimiter=args.delimiter, tax_codes=tax_codes, register=register
    )
    head, items = write_csv(invoices, args.csv_out, options)
    seen.save()
    if billed is not None:
        billed.save()
    for reason in skipped:
        print(f"skipped {reason}", file=sys.stderr)
    print(f"exported {len(invoices)} invoices to {head} and {items}", file=sys.stderr)
    return 0


def _cmd_pay(args: argparse.Namespace) -> int:
    from datetime import date, datetime

    from .payments import PaymentLedger, build_proposal
    from .schema import Invoice
    from .sepa import Debtor, build_pain001, transfers

    target = Path(args.path)
    if not target.exists():
        print(f"error: {target} does not exist", file=sys.stderr)
        return 2
    try:
        run_date = date.fromisoformat(args.run_date) if args.run_date else date.today()
        debtor = (
            Debtor(args.debtor_name, args.debtor_iban, args.debtor_bic)
            if args.debtor_iban
            else None
        )
        register = SupplierRegister.load(args.suppliers) if args.suppliers else None
    except (ValueError, OSError, RegisterError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    documents, skipped = [], []
    for record in load_records(target):
        source = record.get("source", "?")
        if "invoice" not in record or not record.get("ok", False):
            skipped.append(f"{source} (not a valid extraction)")
        elif record.get("needs_review") and not args.include_review:
            skipped.append(f"{source} (needs review)")
        else:
            documents.append((source, Invoice.model_validate(record["invoice"])))
    ledger = PaymentLedger(args.payment_ledger) if args.payment_ledger else None
    proposal = build_proposal(documents, run_date, args.horizon_days, register, ledger)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "payment_proposal.csv").write_text(proposal.to_csv(), encoding="utf-8")
    summary = proposal.summary() | {"skipped": len(skipped)}
    if debtor and proposal.to_pay:
        created = datetime.now().replace(microsecond=0)
        message_id = args.message_id or f"PAY-{run_date:%Y%m%d}-{created:%H%M%S}"
        xml = build_pain001(proposal, debtor, message_id, created)
        (out / "pain001.xml").write_bytes(xml)
        summary["bank_file"] = str(out / "pain001.xml")
        if ledger is not None:  # only once the bank file exists
            for transfer in transfers(proposal):
                for line in transfer.lines:
                    ledger.record(line, transfer.end_to_end)
            ledger.save()
    for reason in skipped:
        print(f"skipped {reason}", file=sys.stderr)
    print(json.dumps(summary, indent=2))
    return 0


def _cmd_reconcile(args: argparse.Namespace) -> int:
    from .camt import read_camt053
    from .payments import PaymentLedger
    from .reconcile import reconcile
    from .sepa import read_pain001

    try:
        sent = read_pain001(Path(args.payments).read_bytes())
        statements = [s for path in args.statements for s in read_camt053(Path(path).read_bytes())]
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    result = reconcile(sent, statements)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "reconciliation.csv").write_text(result.to_csv(), encoding="utf-8")
    summary = result.summary()
    if args.payment_ledger:
        ledger = PaymentLedger(args.payment_ledger)
        released = 0
        for line in result.by_status("returned"):
            released += len(ledger.release(line.transfer.end_to_end, line.reason))
        ledger.save()
        summary["released"] = released
    for line in result.open_items:
        row = line.row()
        print(f"{line.status}: {row['end_to_end'] or row['entry']} {line.reason}", file=sys.stderr)
    print(json.dumps(summary, indent=2))
    return 1 if args.fail_on_open and result.open_items else 0


def _cmd_simulate_bank(args: argparse.Namespace) -> int:
    from decimal import Decimal, InvalidOperation

    from .bank_sim import HAZARDS, ExtraDebit, simulate_statement, statement_xml
    from .sepa import read_pain001

    try:
        sent = read_pain001(Path(args.payments).read_bytes())
        hazards = {}
        for spec in args.hazard:
            number, _, hazard = spec.partition("=")
            if hazard not in HAZARDS or not number.isdigit():
                raise ValueError(f"--hazard {spec}: use N=" + "|".join(HAZARDS))
            if not 1 <= int(number) <= len(sent):
                raise ValueError(f"--hazard {spec}: the file has {len(sent)} transfers")
            hazards[sent[int(number) - 1].end_to_end] = hazard
        extra = []
        for spec in args.extra_debit:
            amount, _, payee = spec.partition(":")
            day = min((t.pay_date for t in sent), default=None)
            extra.append(ExtraDebit(Decimal(amount), day, payee or "Unknown payee"))
    except (OSError, ValueError, InvalidOperation) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    stmt = simulate_statement(sent, args.account, hazards, extra, args.statement_id)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(statement_xml(stmt))
    summary = {"transfers": len(sent), "entries": len(stmt.entries), "statement": str(out)}
    print(json.dumps(summary | {"hazards": len(hazards)}, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="invoice-agent",
        description="Extract validated JSON from invoice PDFs.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command")

    ext = sub.add_parser("extract", help="extract a PDF/TXT file or every one in a folder")
    ext.add_argument("path", help="invoice file or folder")
    ext.add_argument("--extractor", choices=["regex", "claude"], default="regex")
    ext.add_argument("--model", help="Claude model (default: $INVOICE_AGENT_MODEL)")
    ext.add_argument("--out", help="write <name>.json per invoice into this folder")
    ext.add_argument("--review-queue", help="append low-confidence invoices to this JSONL file")
    ext.add_argument("--max-retries", type=int, default=MAX_RETRIES)
    ext.add_argument(
        "--suppliers",
        metavar="CSV",
        help="supplier register (supplier_id;name;vat_id;ibans): unknown suppliers and "
        "bank accounts not on file go to review",
    )
    ext.add_argument(
        "--purchase-orders",
        metavar="CSV",
        help="open order lines (po_number;supplier_vat_id;currency;description;quantity;"
        "unit_price): invoices that do not match their order go to review",
    )
    ext.add_argument(
        "--po-ledger",
        metavar="JSONL",
        help="units billed on earlier invoices (written by export-csv --po-ledger); "
        "they count towards the ordered quantity",
    )
    ext.add_argument(
        "--goods-receipts",
        metavar="CSV",
        help="received quantities (po_number;description;quantity): billing more units "
        "than were received goes to review (three-way match)",
    )
    ext.set_defaults(func=_cmd_extract)

    ev = sub.add_parser("eval", help="score an extractor on the 30-invoice eval set")
    ev.add_argument("--extractor", choices=["regex", "claude"], default="regex")
    ev.add_argument("--model", help="Claude model (default: $INVOICE_AGENT_MODEL)")
    ev.add_argument("--out", default="reports", help="folder for JSON + markdown reports")
    ev.add_argument("--max-retries", type=int, default=MAX_RETRIES)
    ev.add_argument("--min-field-accuracy", type=float, help="gate: overall field accuracy")
    ev.add_argument("--min-clean-exact", type=float, help="gate: exact-match rate on clean set")
    ev.set_defaults(func=_cmd_eval)

    rev = sub.add_parser(
        "eval-review", help="inject known errors and measure how many the review queue catches"
    )
    rev.add_argument("--out", default="reports", help="folder for JSON + markdown reports")
    rev.add_argument(
        "--held-out", type=int, metavar="N", help="use N invoices outside the eval set instead"
    )
    rev.add_argument(
        "--suppliers",
        action="store_true",
        help="also check against a supplier register that knows every supplier and account",
    )
    rev.add_argument("--min-detection", type=float, help="gate: share of errors flagged")
    rev.add_argument("--max-false-alarms", type=float, help="gate: share of good invoices flagged")
    rev.set_defaults(func=_cmd_eval_review)

    po = sub.add_parser(
        "eval-po", help="bill against purchase orders with known deviations, measure the match"
    )
    po.add_argument("--out", default="reports", help="folder for JSON + markdown reports")
    po.add_argument(
        "--held-out", type=int, metavar="N", help="use N invoices outside the eval set instead"
    )
    po.add_argument(
        "--goods-receipts",
        action="store_true",
        help="three-way: also receive the orders and add deviations in what was received",
    )
    po.add_argument("--min-detection", type=float, help="gate: share of deviations flagged")
    po.add_argument(
        "--max-false-alarms", type=float, help="gate: share of acceptable invoices flagged"
    )
    po.set_defaults(func=_cmd_eval_po)

    epay = sub.add_parser(
        "eval-pay", help="payment proposal from PDFs against the ground truth, with hazards"
    )
    epay.add_argument("--out", default="reports", help="folder for JSON + markdown reports")
    epay.add_argument(
        "--held-out", type=int, metavar="N", help="use N invoices outside the eval set instead"
    )
    epay.add_argument("--max-wrong", type=int, help="gate: payments that differ from the truth")
    epay.add_argument(
        "--min-agreement", type=float, help="gate: share of runs that match the truth"
    )
    epay.set_defaults(func=_cmd_eval_pay)

    erec = sub.add_parser(
        "eval-reconcile", help="payment runs booked by the bank simulator, then reconciled"
    )
    erec.add_argument("--out", default="reports", help="folder for JSON + markdown reports")
    erec.add_argument(
        "--held-out", type=int, metavar="N", help="use N invoices outside the eval set instead"
    )
    erec.add_argument(
        "--max-false-clears", type=int, help="gate: unpaid transfers reported as cleared"
    )
    erec.add_argument(
        "--min-accuracy",
        type=float,
        help="gate: share of transfers with the right status (also: the ledger must be right)",
    )
    erec.set_defaults(func=_cmd_eval_reconcile)

    desk = sub.add_parser("review", help="list, approve or reject invoices in the review queue")
    actions = desk.add_subparsers(dest="action", required=True)
    for action, text in (
        ("list", "show what is waiting and why"),
        ("approve", "write the invoice as a verified record for export-csv"),
        ("reject", "close it without exporting"),
    ):
        act = actions.add_parser(action, help=text)
        act.add_argument("queue", help="JSONL file from extract --review-queue")
        if action != "list":
            act.add_argument("source", help="id or file name as shown by 'review list'")
        if action == "approve":
            act.add_argument("--out", required=True, help="folder with extraction records")
            act.add_argument(
                "--set",
                action="append",
                default=[],
                metavar="FIELD=VALUE",
                help="correct a field first, e.g. total=124.00 or line_items.0.amount=10.00",
            )
        if action == "reject":
            act.add_argument("--reason", required=True)
        act.set_defaults(func=_cmd_review)

    exp = sub.add_parser(
        "export-csv", help="turn extraction JSON records into IFS-style supplier invoice CSV"
    )
    exp.add_argument("path", help="folder of extraction JSON records (from extract --out)")
    exp.add_argument("--csv-out", default="erp-export", help="folder for the two CSV files")
    exp.add_argument(
        "--ledger", help="JSONL file of exported invoices; skips ones exported by an earlier run"
    )
    exp.add_argument(
        "--po-ledger",
        metavar="JSONL",
        help="append the units of exported invoices per purchase order line, for "
        "extract --po-ledger",
    )
    exp.add_argument("--company", default="10", help="IFS company id")
    exp.add_argument(
        "--suppliers",
        metavar="CSV",
        help="supplier register: export its supplier_id, skip suppliers that are not in it",
    )
    exp.add_argument("--delimiter", default=";")
    exp.add_argument(
        "--tax-code",
        action="append",
        default=[],
        metavar="RATE=CODE",
        help="map a VAT rate to an IFS tax code, e.g. 25.5=FI-STD (repeatable)",
    )
    exp.add_argument(
        "--include-review",
        action="store_true",
        help="also export invoices flagged for human review",
    )
    exp.set_defaults(func=_cmd_export_csv)

    pay = sub.add_parser(
        "pay", help="payment proposal and SEPA pain.001 file from approved extraction records"
    )
    pay.add_argument("path", help="folder of extraction JSON records (from extract --out)")
    pay.add_argument("--out", default="payments", help="folder for the proposal and bank file")
    pay.add_argument("--run-date", help="YYYY-MM-DD of the payment run (default today)")
    pay.add_argument(
        "--horizon-days", type=int, default=7, help="pay what falls due before the next run"
    )
    pay.add_argument("--debtor-name", default="Buyer", help="paying company name")
    pay.add_argument(
        "--debtor-iban", help="account to debit; without it only the proposal CSV is written"
    )
    pay.add_argument("--debtor-bic")
    pay.add_argument("--message-id", help="pain.001 MsgId (default PAY-<date>-<time>)")
    pay.add_argument(
        "--suppliers", metavar="CSV", help="supplier register: pay only to accounts on file"
    )
    pay.add_argument(
        "--payment-ledger",
        metavar="JSONL",
        help="invoices paid by earlier runs are held; this run's payments are appended",
    )
    pay.add_argument(
        "--include-review", action="store_true", help="also pay invoices flagged for review"
    )
    pay.set_defaults(func=_cmd_pay)

    rec = sub.add_parser(
        "reconcile", help="match a pain.001 payment file with camt.053 bank statements"
    )
    rec.add_argument("payments", help="pain.001 file sent to the bank (from pay)")
    rec.add_argument("statements", nargs="+", help="camt.053 statements covering the run")
    rec.add_argument("--out", default="reconciliation", help="folder for reconciliation.csv")
    rec.add_argument(
        "--payment-ledger",
        metavar="JSONL",
        help="release returned transfers from the ledger so the next run pays them again",
    )
    rec.add_argument(
        "--fail-on-open", action="store_true", help="exit 1 when anything is not cleared"
    )
    rec.set_defaults(func=_cmd_reconcile)

    sim = sub.add_parser(
        "simulate-bank", help="pretend bank: a camt.053 statement for a pain.001 file (testing)"
    )
    sim.add_argument("payments", help="pain.001 file")
    sim.add_argument("--out", default="camt053.xml", help="statement file to write")
    sim.add_argument("--account", required=True, help="IBAN of the debited account")
    sim.add_argument("--statement-id", default="SIM-STMT")
    sim.add_argument(
        "--hazard",
        action="append",
        default=[],
        metavar="N=KIND",
        help="what happens to transfer N (1 = first in the file): "
        "return, short, missing, pending, twice, no-id; repeatable",
    )
    sim.add_argument(
        "--extra-debit",
        action="append",
        default=[],
        metavar="AMOUNT[:PAYEE]",
        help="a debit nobody sent; repeatable",
    )
    sim.set_defaults(func=_cmd_simulate_bank)

    gen = sub.add_parser("generate", help="write fictional invoice PDFs with ground truth")
    gen.add_argument("out", help="output folder")
    gen.add_argument("--count", type=int, default=5)
    gen.add_argument("--start-seed", type=int, default=1)
    gen.add_argument("--eval-set", action="store_true", help="the fixed 30-invoice eval set")
    gen.add_argument("--credit-notes", action="store_true", help="credit notes, not invoices")
    gen.add_argument(
        "--supplier-register",
        metavar="CSV",
        help="also write a supplier register that knows these suppliers and bank accounts",
    )
    gen.add_argument(
        "--purchase-orders",
        metavar="CSV",
        help="print a PO number on each invoice and write the matching open order lines",
    )
    gen.add_argument(
        "--goods-receipts",
        metavar="CSV",
        help="with --purchase-orders: also write receipts for everything ordered",
    )
    gen.add_argument(
        "--payment-terms",
        action="store_true",
        help="print early-payment discount terms for the suppliers that offer one",
    )
    gen.set_defaults(func=_cmd_generate)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        parser.print_help()
        return 0
    return args.func(args)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
