from datetime import date
from decimal import Decimal

import pytest

from invoice_agent.claude_extractor import ClaudeExtractor
from invoice_agent.extractors import ExtractionError, RegexExtractor
from invoice_agent.pdf_text import pdf_to_text
from invoice_agent.pipeline import extract_with_correction, run_extraction
from invoice_agent.synth import make_invoice, render_pdf

TODAY = date(2026, 12, 31)


def _truth(seed=4):
    return make_invoice(seed).invoice.to_json_dict()


def _wrong_total(seed=4):
    data = _truth(seed)
    data["total"] = str(Decimal(data["total"]) + 100)
    return data


def test_first_attempt_valid_needs_no_retry(fake_client):
    client = fake_client([_truth()])
    result = extract_with_correction(ClaudeExtractor(client=client), "x", today=TODAY)
    assert result.ok and result.attempts == 1 and result.feedback == []
    assert len(client.messages.calls) == 1


def test_arithmetic_error_is_sent_back_and_fixed(fake_client):
    client = fake_client([_wrong_total(), _truth()])
    result = extract_with_correction(ClaudeExtractor(client=client), "x", today=TODAY)

    assert result.ok and result.attempts == 2
    assert result.feedback[0][0].startswith("total:")
    retry_messages = client.messages.calls[1]["messages"]
    assert [m["role"] for m in retry_messages] == ["user", "assistant", "user"]
    tool_result = retry_messages[2]["content"][0]
    assert tool_result["type"] == "tool_result"
    assert tool_result["tool_use_id"] == "toolu_1"
    assert tool_result["is_error"] is True
    assert "but total is" in tool_result["content"]


def test_schema_error_is_sent_back_and_fixed(fake_client):
    bad = _truth()
    bad["currency"] = "euro"
    client = fake_client([bad, _truth()])
    result = extract_with_correction(ClaudeExtractor(client=client), "x", today=TODAY)
    assert result.ok and result.attempts == 2
    assert result.feedback[0][0].startswith("currency:")


def test_gives_up_after_two_retries_and_keeps_issues(fake_client):
    client = fake_client([_wrong_total()] * 3)
    result = extract_with_correction(ClaudeExtractor(client=client), "x", today=TODAY)
    assert not result.ok
    assert result.attempts == 3
    assert len(client.messages.calls) == 3
    assert [i.field for i in result.issues] == ["total"]


def test_never_schema_valid_raises_with_partial(fake_client):
    client = fake_client([{"invoice_number": "A"}] * 3)
    with pytest.raises(ExtractionError) as exc:
        extract_with_correction(ClaudeExtractor(client=client), "x", today=TODAY)
    assert exc.value.partial == {"invoice_number": "A"}


def test_run_extraction_with_baseline_validates_without_retries(tmp_path):
    item = make_invoice(2)
    text = pdf_to_text(render_pdf(item, tmp_path / "a.pdf")).text
    result = run_extraction(RegexExtractor(), text, today=TODAY)
    assert result.ok and result.extractor == "regex-baseline" and result.attempts == 1
