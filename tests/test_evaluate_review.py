import json

from invoice_agent.cli import main
from invoice_agent.evaluate_review import held_out, run_review_eval, to_markdown
from invoice_agent.faults import FAULTS
from invoice_agent.synth import eval_set, make_invoice


def test_report_counts_injected_and_flagged_errors():
    report = run_review_eval([make_invoice(1), make_invoice(2)])
    assert report["invoices"] == 2
    assert set(report["by_fault"]) == set(FAULTS)
    total = report["by_fault"]["total: misread digit"]
    assert total == {"injected": 2, "flagged": 2, "missed": []}
    assert report["injected"] == sum(r["injected"] for r in report["by_fault"].values())
    for row in report["by_fault"].values():
        assert row["injected"] - row["flagged"] == len(row["missed"])


def test_correct_invoices_raise_no_false_alarm():
    assert run_review_eval()["false_alarms"] == {}


def test_held_out_invoices_do_not_overlap_the_eval_set():
    items = held_out(10)
    assert {i.variant for i in items} == {"clean", "hard"}
    assert not {i.id for i in items} & {i.id for i in eval_set()}


def test_markdown_shows_faults_that_do_not_apply_as_na():
    md = to_markdown(run_review_eval([make_invoice(1)]))
    assert "| due date: invented | 0 | 0 | n/a |" in md


def test_cli_writes_reports_and_gates(tmp_path, capsys):
    argv = ["eval-review", "--held-out", "4", "--out", str(tmp_path)]
    assert main([*argv, "--min-detection", "0.5", "--max-false-alarms", "0"]) == 0
    assert json.loads((tmp_path / "eval-review.json").read_text())["invoices"] == 4
    assert "| **all** |" in (tmp_path / "eval-review.md").read_text()
    assert main([*argv, "--min-detection", "1.01"]) == 1
    assert "GATE FAILED" in capsys.readouterr().err


def test_supplier_register_catches_the_redirected_account_without_false_alarms():
    name = "IBAN: replaced by another valid account"
    without = run_review_eval()
    with_register = run_review_eval(register=True)
    assert without["by_fault"][name]["flagged"] == 0  # every checksum and sum still passes
    row = with_register["by_fault"][name]
    assert row["injected"] > 0 and row["flagged"] == row["injected"]
    assert with_register["false_alarms"] == {}
    assert with_register["flagged"] > without["flagged"]


def test_cli_suppliers_flag_writes_its_own_report(tmp_path):
    argv = ["eval-review", "--held-out", "4", "--suppliers", "--out", str(tmp_path)]
    assert main(argv) == 0
    report = json.loads((tmp_path / "eval-review-suppliers.json").read_text())
    assert report["supplier_register"] is True
    assert "(with supplier register)" in (tmp_path / "eval-review-suppliers.md").read_text()
