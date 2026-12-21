from __future__ import annotations

import pytest

from invoice_agent.suppliers import RegisterError, SupplierRegister, normalise_name

REGISTER = """\ufeffsupplier_id;name;vat_id;ibans
S-1001;Pohjola Tools Oy;FI0737546-2;FI21 1234 5600 0007 85
S-1002;Nordbyte Consulting AB;SE556677889901;SE45 5000 0000 0583 9825 7466 | FI2112345600000785
S-1003;Corner Shop Tmi;;
"""


def test_loads_semicolon_csv_with_bom_and_normalises_ids():
    register = SupplierRegister.from_csv(REGISTER)
    assert len(register) == 3
    pohjola = register.by_vat_id("fi 07375462")
    assert pohjola is not None and pohjola.supplier_id == "S-1001"
    assert pohjola.ibans == {"FI2112345600000785"}
    assert len(register.by_vat_id("SE556677889901").ibans) == 2


def test_comma_delimiter_and_column_order_do_not_matter():
    text = "name,supplier_id,vat_id\nPohjola Tools Oy,S-1,FI07375462\n"
    assert SupplierRegister.from_csv(text).by_vat_id("FI07375462").supplier_id == "S-1"


def test_name_lookup_ignores_case_punctuation_and_legal_form():
    register = SupplierRegister.from_csv(REGISTER)
    assert normalise_name("POHJOLA TOOLS OY.") == normalise_name("Pohjola Tools")
    assert register.by_name("corner shop").supplier_id == "S-1003"
    assert register.by_name("Unknown Ltd") is None


def test_find_prefers_vat_id_and_does_not_fall_back_to_name():
    register = SupplierRegister.from_csv(REGISTER)
    assert register.find("SE556677889901", "Pohjola Tools Oy").supplier_id == "S-1002"
    # A VAT id that is not on file must not be "rescued" by a matching name.
    assert register.find("FI99999999", "Pohjola Tools Oy") is None
    assert register.find(None, "Pohjola Tools Oy").supplier_id == "S-1001"


def test_missing_column_and_duplicate_id_are_errors():
    with pytest.raises(RegisterError, match="supplier_id"):
        SupplierRegister.from_csv("name;vat_id\nA;FI1\n")
    with pytest.raises(RegisterError, match="twice"):
        SupplierRegister.from_csv("supplier_id;name\nS-1;A\nS-1;B\n")
    with pytest.raises(RegisterError, match="line 3"):
        SupplierRegister.from_csv("supplier_id;name\nS-1;A\n;B\n")


def test_round_trips_through_csv(tmp_path):
    register = SupplierRegister.from_csv(REGISTER)
    path = tmp_path / "suppliers.csv"
    path.write_text(register.to_csv(), encoding="utf-8")
    again = SupplierRegister.load(path)
    assert again.suppliers == register.suppliers
