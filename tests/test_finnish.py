import pytest

from invoice_agent.finnish import (
    format_iban,
    is_valid_fi_reference,
    is_valid_iban,
    is_valid_payment_reference,
    is_valid_rf_reference,
    is_valid_y_tunnus,
    make_iban,
    make_reference,
    make_rf_reference,
    vat_id_to_y_tunnus,
    y_tunnus_check_digit,
    y_tunnus_to_vat_id,
)

# Public example ids from Finnish bank / tax administration documentation.
VALID_Y = "0737546-2"
EXAMPLE_IBAN = "FI21 1234 5600 0007 85"


@pytest.mark.parametrize("value", [VALID_Y, "07375462", "FI07375462", "fi0737546-2"])
def test_valid_y_tunnus_forms(value):
    assert is_valid_y_tunnus(value)


@pytest.mark.parametrize("value", ["0737546-3", "0737546-", "FI0737546", "abc", ""])
def test_invalid_y_tunnus(value):
    assert not is_valid_y_tunnus(value)


def test_y_tunnus_check_digit_remainder_one_has_no_valid_id():
    # weights 7,9,10,5,8,4,2 on 0000001 -> 2 -> remainder 2 -> check 9
    assert y_tunnus_check_digit("0000001") == 9
    bodies = [f"{n:07d}" for n in range(200)]
    assert any(y_tunnus_check_digit(b) is None for b in bodies)


def test_y_tunnus_vat_round_trip():
    assert y_tunnus_to_vat_id(VALID_Y) == "FI07375462"
    assert vat_id_to_y_tunnus("FI07375462") == VALID_Y
    with pytest.raises(ValueError):
        y_tunnus_to_vat_id("0737546-3")


def test_reference_check_digit_and_validation():
    assert make_reference(1234) == "12344"
    assert make_reference("1232") == "12328"
    assert is_valid_fi_reference("12344")
    assert is_valid_fi_reference("1 2344")
    assert not is_valid_fi_reference("12345")
    assert not is_valid_fi_reference("12")  # too short


def test_rf_reference_round_trip():
    rf = make_rf_reference("12344")
    assert rf.startswith("RF") and rf.endswith("12344")
    assert is_valid_rf_reference(rf)
    assert is_valid_payment_reference(rf)
    assert not is_valid_rf_reference(rf[:2] + "00" + rf[4:])
    # ISO 11649 example
    assert is_valid_rf_reference("RF18 5390 0754 7034")


def test_iban_validation():
    assert is_valid_iban(EXAMPLE_IBAN)
    assert is_valid_iban("DE89 3704 0044 0532 0130 00")
    assert not is_valid_iban("FI21 1234 5600 0007 86")  # wrong check digit
    assert not is_valid_iban("FI21 1234 5600 0007 8")  # wrong length for FI
    assert not is_valid_iban("not an iban")


def test_make_and_format_iban():
    assert make_iban("FI", "12345600000785") == "FI2112345600000785"
    assert format_iban("FI2112345600000785") == EXAMPLE_IBAN
