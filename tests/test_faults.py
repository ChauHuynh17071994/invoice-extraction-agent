import pytest

from invoice_agent.faults import FAULTS, inject
from invoice_agent.schema import Invoice
from invoice_agent.synth import eval_set

INVOICES = [item.invoice for item in eval_set()]


@pytest.mark.parametrize("name", FAULTS)
def test_fault_changes_the_invoice_but_keeps_it_schema_valid(name):
    broken = [(inv, inject(name, inv, seed)) for seed, inv in enumerate(INVOICES)]
    applied = [(inv, bad) for inv, bad in broken if bad is not None]
    assert applied, f"{name} never applies to the eval set"
    for inv, bad in applied:
        assert bad != inv
        assert Invoice.model_validate(bad.to_json_dict()) == bad


@pytest.mark.parametrize("name", FAULTS)
def test_injection_is_reproducible_and_leaves_the_original_alone(name):
    before = [inv.to_json_dict() for inv in INVOICES]
    first = [inject(name, inv, 7) for inv in INVOICES]
    assert [inject(name, inv, 7) for inv in INVOICES] == first
    assert [inv.to_json_dict() for inv in INVOICES] == before


def test_redirected_iban_passes_the_checksum_and_is_printed_on_the_page():
    from invoice_agent.faults import reprint
    from invoice_agent.finnish import is_valid_iban

    name = "IBAN: replaced by another valid account"
    for seed, inv in enumerate(INVOICES):
        bad = inject(name, inv, seed)
        if bad is None:
            continue
        assert bad.iban != inv.iban and is_valid_iban(bad.iban)
        assert len(bad.iban) == len(inv.iban) and bad.iban[:2] == inv.iban[:2]
        page = reprint(f"IBAN: {inv.iban}\n", inv, bad)
        assert page == f"IBAN: {bad.iban}\n"
