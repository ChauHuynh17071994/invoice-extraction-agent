from invoice_agent.duplicates import DuplicateFilter, invoice_key
from invoice_agent.synth import make_invoice


def _with(invoice, **update):
    return invoice.model_copy(update=update)


def test_key_ignores_case_spacing_and_punctuation_in_the_number():
    inv = make_invoice(1).invoice
    a = _with(inv, invoice_number="INV-2026-0042")
    assert invoice_key(a) == invoice_key(_with(inv, invoice_number="inv 2026/0042"))
    assert invoice_key(a) != invoice_key(_with(inv, invoice_number="INV-2026-0043"))


def test_key_falls_back_to_the_supplier_name():
    inv = make_invoice(1).invoice
    plain = _with(inv, supplier=_with(inv.supplier, vat_id=None, name="Pohjola Tools Oy"))
    shouty = _with(inv, supplier=_with(inv.supplier, vat_id=None, name="POHJOLA  TOOLS OY"))
    assert invoice_key(plain) == invoice_key(shouty)


def test_filter_reports_the_first_source():
    seen = DuplicateFilter()
    a, b = make_invoice(1).invoice, make_invoice(2).invoice
    assert seen.check(a, "a.pdf") is None
    assert seen.check(b, "b.pdf") is None
    assert seen.check(_with(a, total=a.total + 1), "a-again.pdf") == "a.pdf"


def test_same_number_from_another_supplier_is_not_a_duplicate():
    seen = DuplicateFilter()
    a = make_invoice(1).invoice
    other = _with(a, supplier=_with(a.supplier, vat_id="SE556677889901"))
    assert seen.check(a, "a.pdf") is None
    assert seen.check(other, "other.pdf") is None


def test_ledger_remembers_between_runs_once_saved(tmp_path):
    ledger = tmp_path / "state" / "ledger.jsonl"
    a, b = make_invoice(1).invoice, make_invoice(2).invoice

    crashed = DuplicateFilter(ledger)
    crashed.check(a, "a.pdf")  # export failed, save() never called
    first = DuplicateFilter(ledger)
    assert first.check(a, "a.pdf") is None
    first.save()
    first.save()  # idempotent

    second = DuplicateFilter(ledger)
    assert second.check(a, "a-resent.pdf") == "a.pdf"
    assert second.check(b, "b.pdf") is None
    second.save()
    assert len(ledger.read_text(encoding="utf-8").splitlines()) == 2
