import json
from decimal import Decimal

from invoice_agent.cli import main
from invoice_agent.evaluate_po import SHOULD_FLAG, SHOULD_PASS, rebill, run_po_eval
from invoice_agent.synth import make_hard_invoice, make_invoice
from invoice_agent.validation import validate_invoice


def test_rebill_keeps_the_invoice_consistent():
    inv = make_invoice(3).invoice
    lines = [inv.line_items[0].model_copy(update={"quantity": Decimal(7)})]
    changed = rebill(inv, lines)
    assert changed.line_items[0].amount == 7 * inv.line_items[0].unit_price
    assert [i for i in validate_invoice(changed) if i.severity == "error"] == []


def test_every_deviation_keeps_the_invoice_arithmetically_valid():
    import random

    invoices = [make_invoice(s).invoice.model_copy(update={"po_number": f"PO-{s}"}) for s in (1, 2)]
    for name, deviation in (SHOULD_FLAG | SHOULD_PASS).items():
        changed = deviation(invoices[0], invoices, random.Random(name))
        if changed is None:
            continue
        now, earlier = changed if isinstance(changed, tuple) else (changed, [])
        for invoice in [now, *earlier]:
            errors = [i for i in validate_invoice(invoice) if i.severity == "error"]
            assert errors == [], name


def test_small_run_flags_deviations_and_passes_acceptable_changes():
    items = [make_invoice(1), make_invoice(2), make_invoice(5), make_hard_invoice(17)]
    report = run_po_eval(items)
    assert report["extracted"] == 4 and report["not_extracted"] == []
    assert report["false_alarms"] == []
    for name, row in report["by_deviation"].items():
        assert row["applied"] > 0, name
        expected = row["applied"] if row["expected"] == "flag" else 0
        assert row["flagged"] == expected, (name, row)


def test_unreadable_invoices_are_counted_not_scored():
    report = run_po_eval([make_invoice(1), make_hard_invoice(18)])
    assert report["not_extracted"] == ["hard-018"]
    assert report["extracted"] == 1


def test_cli_writes_reports_and_applies_the_gate(tmp_path, capsys, monkeypatch):
    import invoice_agent.evaluate_po as mod

    real = mod.run_po_eval
    monkeypatch.setattr(mod, "run_po_eval", lambda items=None: real([make_invoice(1)]))
    out = tmp_path / "reports"
    assert main(["eval-po", "--out", str(out), "--min-detection", "1.0"]) == 0
    report = json.loads((out / "eval-po.json").read_text())
    assert report["detection_rate"] == 1.0
    assert "Purchase order match" in (out / "eval-po.md").read_text()
    monkeypatch.setattr(
        mod, "run_po_eval", lambda items=None: {**real([make_invoice(1)]), "detection_rate": 0.5}
    )
    assert main(["eval-po", "--out", str(out), "--min-detection", "0.9"]) == 1
    assert "GATE FAILED" in capsys.readouterr().err


def test_history_deviations_use_a_ledger_of_earlier_invoices():
    report = run_po_eval([make_invoice(1), make_invoice(5)])
    again = report["by_deviation"]["order billed again in full"]
    rest = report["by_deviation"]["rest of a partial delivery"]
    assert again["applied"] == again["flagged"] == 2
    assert rest["applied"] > 0 and rest["flagged"] == 0
