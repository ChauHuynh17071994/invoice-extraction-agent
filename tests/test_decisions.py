import json
from datetime import date

import pytest

from invoice_agent.cli import main
from invoice_agent.decisions import ReviewDesk, ReviewError
from invoice_agent.pipeline import ExtractionResult
from invoice_agent.review import ReviewQueue, field_confidence
from invoice_agent.synth import make_invoice
from invoice_agent.validation import validate_invoice

TODAY = date(2026, 12, 31)


def _queue(path, source="a.pdf", **update):
    """Queue invoice 4 with some fields extracted wrongly."""
    inv = make_invoice(4).invoice.model_copy(update=update)
    result = ExtractionResult(inv, validate_invoice(inv, today=TODAY), "test")
    ReviewQueue(path).add(source, result, field_confidence(result, "Invoice"))
    return make_invoice(4).invoice


@pytest.fixture
def queue(tmp_path):
    return tmp_path / "review.jsonl"


def test_approve_with_a_correction_writes_a_record_and_an_audit_line(queue, tmp_path):
    truth = _queue(queue, total=make_invoice(4).invoice.total + 10)
    desk = ReviewDesk(queue)
    path = desk.approve("a.pdf", tmp_path / "out", {"total": str(truth.total)}, today=TODAY)

    record = json.loads(path.read_text(encoding="utf-8"))
    assert record["ok"] is True and record["needs_review"] is False
    assert record["invoice"] == truth.to_json_dict()
    [logged] = desk.decisions.entries()
    change = {"field": "total", "from": str(truth.total + 10), "to": str(truth.total)}
    assert logged["decision"] == "approved" and logged["corrections"] == [change]
    assert desk.pending() == []


def test_an_invoice_that_still_fails_a_check_stays_in_the_queue(queue, tmp_path):
    _queue(queue, total=make_invoice(4).invoice.total + 10)
    desk = ReviewDesk(queue)
    with pytest.raises(ReviewError, match="still failing: total"):
        desk.approve("a.pdf", tmp_path / "out", today=TODAY)
    assert len(desk.pending()) == 1 and not (tmp_path / "out").exists()


@pytest.mark.parametrize(
    ("corrections", "message"),
    [
        ({"totl": "1.00"}, "unknown field 'totl'"),
        ({"line_items.99.amount": "1.00"}, "unknown field"),
        ({"supplier": "Oy"}, "not a single value"),
        ({"issue_date": "soon"}, "issue_date"),
    ],
)
def test_bad_corrections_are_refused(queue, tmp_path, corrections, message):
    _queue(queue)
    with pytest.raises(ReviewError, match=message):
        ReviewDesk(queue).approve("a.pdf", tmp_path / "out", corrections, today=TODAY)


def test_nested_and_cleared_fields(queue, tmp_path):
    _queue(queue)
    fixes = {"supplier.name": "Uusi Nimi Oy", "line_items.0.description": "Vasara", "due_date": ""}
    path = ReviewDesk(queue).approve("a.pdf", tmp_path / "out", fixes, today=TODAY)
    invoice = json.loads(path.read_text(encoding="utf-8"))["invoice"]
    assert invoice["supplier"]["name"] == "Uusi Nimi Oy"
    assert invoice["line_items"][0]["description"] == "Vasara"
    assert invoice["due_date"] is None


def test_reject_closes_the_entry_once(queue):
    _queue(queue)
    desk = ReviewDesk(queue)
    desk.reject("a.pdf", "not ours")
    assert desk.pending() == []
    with pytest.raises(ReviewError, match="not waiting"):
        desk.reject("a.pdf", "again")


def test_source_cannot_choose_the_output_folder(queue, tmp_path):
    _queue(queue, source="../../etc/evil.pdf")
    path = ReviewDesk(queue).approve("../../etc/evil.pdf", tmp_path / "out", today=TODAY)
    assert path == tmp_path / "out" / "evil.json"


def test_cli_queue_to_csv(queue, tmp_path, capsys):
    truth = _queue(queue, total=make_invoice(4).invoice.total + 10)
    assert main(["review", "list", str(queue)]) == 0
    listed = capsys.readouterr()
    assert "a.pdf: check" in listed.out and "but total is" in listed.out
    assert "1 waiting" in listed.err

    approve = ["review", "approve", str(queue), "a.pdf", "--out", str(tmp_path / "out")]
    assert main(approve) == 2
    assert main([*approve, "--set", "total"]) == 2
    assert main([*approve, "--set", f"total={truth.total}"]) == 0
    assert main(["export-csv", str(tmp_path / "out"), "--csv-out", str(tmp_path / "erp")]) == 0
    assert "exported 1 invoices" in capsys.readouterr().err
    assert main(["review", "reject", str(queue), "a.pdf", "--reason", "late"]) == 2


def test_two_uploads_with_the_same_name_are_both_reviewed(queue, tmp_path):
    first = _queue(queue, "invoice.pdf")
    _queue(queue, "invoice.pdf")  # identical re-run: still one entry
    _queue(queue, "invoice.pdf", invoice_number="OTHER-7")
    desk = ReviewDesk(queue)
    a, b = desk.pending()
    with pytest.raises(ReviewError, match=f"use an id: {a['id']}, {b['id']}"):
        desk.approve("invoice.pdf", tmp_path, today=TODAY)

    paths = [desk.approve(e["id"], tmp_path / "out", today=TODAY) for e in (a, b)]

    numbers = [json.loads(p.read_text())["invoice"]["invoice_number"] for p in paths]
    assert numbers == [first.invoice_number, "OTHER-7"]


def test_approval_replaces_the_record_the_entry_came_from(queue, tmp_path):
    _queue(queue)
    [entry] = ReviewDesk(queue).pending()
    original = {"source": "a.pdf", "needs_review": True, "invoice": entry["invoice"]}
    (tmp_path / "a.json").write_text(json.dumps(original), encoding="utf-8")
    path = ReviewDesk(queue).approve("a.pdf", tmp_path, {"invoice_number": "FIXED-1"}, today=TODAY)
    assert path == tmp_path / "a.json"
    assert json.loads(path.read_text())["needs_review"] is False
