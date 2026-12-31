import json

from invoice_agent.cli import main
from invoice_agent.evaluate_reconcile import EXPECTED, run_reconcile_eval, to_markdown
from invoice_agent.synth import eval_set


def _items():
    return eval_set()[:12]


def test_every_hazard_is_classified_and_nothing_is_falsely_cleared():
    report = run_reconcile_eval(_items())
    assert report["transfers"] > 0 and report["checked"] > 0
    assert report["false_clears"] == 0
    assert report["correct"] == report["checked"]
    assert report["unknown_debits_found"] == report["unknown_debits"]
    assert report["ledger_correct"] == report["ledger_checked"] > 0
    assert set(report["by_hazard"]) == {"none", *[h for h in EXPECTED if h]}
    md = to_markdown(report)
    assert "| return | returned |" in md and "false clears" in md


def test_the_same_seed_gives_the_same_report():
    a, b = run_reconcile_eval(_items(), seed=3), run_reconcile_eval(_items(), seed=3)
    assert a["by_hazard"] == b["by_hazard"]


def test_cli_writes_reports_and_gates(tmp_path, capsys):
    out = tmp_path / "reports"
    assert (
        main(
            [
                "eval-reconcile",
                "--out",
                str(out),
                "--max-false-clears",
                "0",
                "--min-accuracy",
                "1.0",
            ]
        )
        == 0
    )
    report = json.loads((out / "eval-reconcile.json").read_text())
    assert report["false_clears"] == 0
    assert (out / "eval-reconcile.md").read_text().startswith("### Bank reconciliation")
    assert main(["eval-reconcile", "--out", str(out), "--min-accuracy", "1.01"]) == 1
    assert "GATE FAILED" in capsys.readouterr().err
