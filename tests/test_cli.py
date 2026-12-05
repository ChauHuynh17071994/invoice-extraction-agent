import json

from invoice_agent.cli import main
from invoice_agent.synth import generate


def test_extract_single_pdf_prints_json(tmp_path, capsys):
    [item] = generate(tmp_path, 1, start_seed=3)
    assert main(["extract", str(tmp_path / f"{item.id}.pdf")]) == 0
    record = json.loads(capsys.readouterr().out)
    assert record["ok"] is True
    assert record["needs_review"] is False
    assert record["invoice"] == item.invoice.to_json_dict()


def test_extract_folder_writes_one_json_per_file(tmp_path, capsys):
    items = generate(tmp_path / "in", 3)
    (tmp_path / "in" / "broken.txt").write_text("not an invoice\n", encoding="utf-8")
    queue = tmp_path / "review.jsonl"

    code = main(
        [
            "extract",
            str(tmp_path / "in"),
            "--out",
            str(tmp_path / "out"),
            "--review-queue",
            str(queue),
        ]
    )

    assert code == 1  # the broken file fails, the PDFs still get extracted
    for item in items:
        record = json.loads((tmp_path / "out" / f"{item.id}.json").read_text())
        assert record["invoice"]["invoice_number"] == item.invoice.invoice_number
    broken = json.loads((tmp_path / "out" / "broken.json").read_text())
    assert broken["ok"] is False and "schema errors" in broken["error"]
    err = capsys.readouterr().err
    assert "3/4 extracted" in err and "FAILED  broken.txt" in err
    assert not queue.exists()


def test_missing_path_is_a_usage_error(tmp_path, capsys):
    assert main(["extract", str(tmp_path / "nope.pdf")]) == 2
    assert "does not exist" in capsys.readouterr().err


def test_no_command_prints_help(capsys):
    assert main([]) == 0
    assert "extract" in capsys.readouterr().out


def test_generate_eval_set_writes_pdfs_truth_and_manifest(tmp_path, capsys):
    assert main(["generate", str(tmp_path), "--eval-set"]) == 0
    manifest = json.loads((tmp_path / "manifest.json").read_text())
    assert len(manifest) == 30
    assert len(list(tmp_path.glob("*.pdf"))) == 30
    assert (tmp_path / "hard-016.json").exists()
    assert "wrote 30 invoices" in capsys.readouterr().err
