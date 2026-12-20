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
