import pytest

from workbench.units import format_value, parse_value


@pytest.mark.parametrize("text,value", [
    ("10k", 1e4), ("4.7u", 4.7e-6), ("1meg", 1e6), ("1MEG", 1e6), ("2.2kOhm", 2.2e3),
    ("100nF", 100e-9), ("15", 15.0), ("-0.5", -0.5), ("1e3", 1e3), ("3m", 3e-3), (".5p", 0.5e-12),
])
def test_parse_value(text, value):
    assert parse_value(text) == pytest.approx(value)


def test_parse_rejects_garbage():
    with pytest.raises(ValueError):
        parse_value("abc")


@pytest.mark.parametrize("value", [1e4, 4.7e-6, 1e6, 330.0, 0.0022, 1.5e-12])
def test_format_round_trips(value):
    assert parse_value(format_value(value)) == pytest.approx(value, rel=1e-4)
