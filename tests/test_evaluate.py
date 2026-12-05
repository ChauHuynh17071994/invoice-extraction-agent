import json

from invoice_agent.claude_extractor import ClaudeExtractor
from invoice_agent.cli import main
from invoice_agent.evaluate import run_eval, to_markdown
from invoice_agent.extractors import RegexExtractor
from invoice_agent.synth import make_hard_invoice, make_invoice


def test_baseline_report_splits_clean_and_hard():
    items = [make_invoice(1), make_invoice(2), make_hard_invoice(16)]
    report = run_eval(RegexExtractor(), items)
    assert report["extractor"] == "regex-baseline"
    assert report["overall"]["invoices"] == 3
    assert report["by_variant"]["clean"]["exact_match_rate"] == 1.0
    assert [row["id"] for row in report["invoices"]] == ["inv-001", "inv-002", "hard-016"]
    md = to_markdown(report)
    assert "| field_accuracy |" in md and "| total |" in md


def test_claude_path_is_scored_and_reports_usage(fake_client):
    items = [make_hard_invoice(17)]
    client = fake_client([items[0].invoice.to_json_dict()])
    report = run_eval(ClaudeExtractor(client=client, model="m"), items)
    assert report["overall"]["exact_match_rate"] == 1.0
    assert report["invoices"][0]["attempts"] == 1
    assert report["usage"]["calls"] == 1
    assert "API calls: 1" in to_markdown(report)


def test_eval_cli_writes_reports_and_applies_the_gate(tmp_path, capsys):
    assert main(["eval", "--out", str(tmp_path), "--min-clean-exact", "1.0"]) == 0
    report = json.loads((tmp_path / "eval-regex-baseline.json").read_text())
    assert report["overall"]["invoices"] == 30
    assert (tmp_path / "eval-regex-baseline.md").exists()

    assert main(["eval", "--out", str(tmp_path), "--min-field-accuracy", "0.99"]) == 1
    assert "GATE FAILED: overall field_accuracy" in capsys.readouterr().err
