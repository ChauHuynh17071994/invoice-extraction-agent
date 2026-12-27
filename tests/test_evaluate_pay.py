import json

from invoice_agent.cli import main
from invoice_agent.evaluate_pay import (
    SHOULD_HOLD,
    SHOULD_PAY,
    compare,
    run_dates,
    run_pay_eval,
    to_markdown,
)
from invoice_agent.payments import build_proposal
from invoice_agent.synth import eval_set, with_payment_terms


def _items():
    # Clean seeds with and without a discount, plus two hard ones.
    items = with_payment_terms(eval_set())
    return items[:8] + items[15:17]


def test_run_dates_cover_discount_due_and_overdue():
    with_discount = next(it for it in _items() if it.invoice.cash_discount).invoice
    assert list(run_dates(with_discount)) == [
        "after issue",
        "last discount day",
        "before due",
        "overdue",
    ]


def test_compare_reports_wrong_amounts():
    item = _items()[0]
    truth = item.invoice
    misread = truth.model_copy(update={"total": truth.total + 1})
    run = truth.due_date
    assert compare([(item.id, truth)], [(item.id, truth)], run)[0] == "same"
    assert compare([(item.id, truth)], [(item.id, misread)], run)[0] == "wrong"
    assert compare([(item.id, truth)], [None], run) == ("review", [])


def test_hazards_hold_or_pay_in_the_truth_itself(tmp_path):
    item = next(it for it in _items() if len(it.invoice.line_items) > 1)
    truth = item.invoice
    pair = (item.id, truth)
    run = run_dates(truth)["before due"]
    for name, hazard in (SHOULD_HOLD | SHOULD_PAY).items():
        case = hazard(item, truth, pair, tmp_path)
        docs = case.pop("truth")
        case.pop("read")
        decisions = {line.decision for line in build_proposal(docs, run, **case).lines}
        if name in SHOULD_PAY:
            assert decisions == {"pay"}, name
        else:
            assert "hold" in decisions, name


def test_small_eval_pays_nothing_wrong():
    report = run_pay_eval(_items())
    assert report["wrong"] == 0
    assert all(row["wrong"] == 0 for row in report["hazards"].values())
    assert report["same"] > 0 and report["discount_taken"] > 0
    assert "Payment proposal" in to_markdown(report)


def test_eval_pay_cli_gate(tmp_path, capsys, monkeypatch):
    import invoice_agent.evaluate_pay as mod

    original = mod.run_pay_eval
    monkeypatch.setattr(mod, "run_pay_eval", lambda items=None: original(_items()))
    assert main(["eval-pay", "--out", str(tmp_path), "--max-wrong", "0"]) == 0
    report = json.loads((tmp_path / "eval-pay.json").read_text(encoding="utf-8"))
    assert report["wrong"] == 0
    assert main(["eval-pay", "--out", str(tmp_path), "--min-agreement", "1.01"]) == 1
    assert "GATE FAILED: agreement" in capsys.readouterr().err
