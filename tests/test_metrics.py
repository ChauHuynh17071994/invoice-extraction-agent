from decimal import Decimal

import pytest

from invoice_agent.metrics import FIELDS, line_item_prf, score_invoice, summarize
from invoice_agent.synth import make_hard_invoice, make_invoice


def test_perfect_prediction_scores_one():
    truth = make_invoice(9).invoice
    score = score_invoice("a", truth.model_copy(deep=True), truth)
    assert score.exact and score.field_accuracy == 1.0 and score.line_f1 == 1.0


def test_money_within_tolerance_and_text_normalisation():
    truth = make_invoice(9).invoice
    pred = truth.model_copy(
        update={
            "total": truth.total + Decimal("0.01"),
            "invoice_number": f"  {truth.invoice_number.lower()} ",
        }
    )
    assert score_invoice("a", pred, truth).fields["total"]
    assert score_invoice("a", pred, truth).fields["invoice_number"]
    off = truth.model_copy(update={"total": truth.total + Decimal("0.02")})
    assert not score_invoice("a", off, truth).fields["total"]


def test_invented_optional_field_is_wrong():
    hard = next(
        make_hard_invoice(s) for s in range(1, 30) if make_hard_invoice(s).invoice.due_date is None
    )
    truth = hard.invoice
    pred = truth.model_copy(update={"due_date": truth.issue_date})
    score = score_invoice("a", pred, truth)
    assert not score.fields["due_date"] and not score.exact


def test_line_item_prf_counts_each_truth_line_once():
    lines = make_invoice(9).invoice.line_items
    assert line_item_prf(lines, lines) == (1.0, 1.0, 1.0)
    p, r, f1 = line_item_prf([lines[0], lines[0]], [lines[0]])
    assert (p, r) == (0.5, 1.0)
    assert f1 == pytest.approx(2 / 3)
    assert line_item_prf([], lines) == (0.0, 0.0, 0.0)


def test_failed_extraction_and_summary():
    truth = make_invoice(9).invoice
    scores = [score_invoice("ok", truth, truth), score_invoice("fail", None, truth)]
    summary = summarize(scores)
    assert summary["invoices"] == 2
    assert summary["extraction_rate"] == 0.5
    assert summary["exact_match_rate"] == 0.5
    assert summary["field_accuracy"] == 0.5
    assert summary["line_item_f1"] == 0.5
    assert set(summary["per_field"]) == set(FIELDS)
