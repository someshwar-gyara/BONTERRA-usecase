"""BR-3: exact cent arithmetic (AC-15, AC-20)."""

import pytest

from community_bridge.errors import DomainError
from community_bridge.money import format_cents, parse_amount


@pytest.mark.parametrize("text,cents", [
    ("300", 30000), ("300.5", 30050), ("300.50", 30050), ("0.01", 1), ("0.10", 10),
    ("1000000.00", 100_000_000), (" 12.34 ", 1234), ("007.00", 700),
])
def test_parse_valid(text, cents):
    assert parse_amount(text) == cents


@pytest.mark.parametrize("bad", [
    "0", "0.00", "-5", "+5", "1.234", "abc", "1e3", "1,000.00", "$300", "", " ", ".5", "5.",
    "1000000.01", "NaN", "Infinity", 300, 300.0, None, True,
])
def test_parse_invalid(bad):
    with pytest.raises(DomainError) as info:
        parse_amount(bad)
    assert info.value.code == "VALIDATION_ERROR"


@pytest.mark.parametrize("cents,text", [(0, "0.00"), (1, "0.01"), (30, "0.30"), (970000, "9700.00"), (-5, "-0.05")])
def test_format(cents, text):
    assert format_cents(cents) == text


def test_no_float_drift():
    # 0.1 + 0.2 != 0.3 in binary floating point; must be exact here.
    assert format_cents(parse_amount("0.10") + parse_amount("0.20")) == "0.30"
