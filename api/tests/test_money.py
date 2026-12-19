from __future__ import annotations

import pytest

from rowflow.money import JS_SAFE, AmountError, cents_json, parse_cents


@pytest.mark.parametrize(
    ("text", "cents"),
    [
        ("239.39", 23939),
        ("75", 7500),
        ("0.00", 0),
        ("0", 0),
        ("-12.50", -1250),
        ("+1.2", 120),
        (" 10.00 ", 1000),
        ("99999999999.99", 9999999999999),
        ("0.01", 1),
    ],
)
def test_parse_cents_exact(text, cents):
    assert parse_cents(text) == cents


@pytest.mark.parametrize(
    "text",
    [
        "",
        "   ",
        ".5",
        "1,50",
        "1e5",
        "nan",
        "inf",
        "-inf",
        "12.345",
        "1.2.3",
        "١٢٣",  # non-ASCII digits
        "100 000",
        "1_000",
        "$10.00",
        "1234567890123456",  # 16 digits
        "99999999999999999.99",
    ],
)
def test_parse_cents_rejects(text):
    with pytest.raises(AmountError):
        parse_cents(text)


def test_parse_cents_rejects_non_text():
    with pytest.raises(AmountError):
        parse_cents(10.5)  # type: ignore[arg-type]


def test_magnitude_cap():
    with pytest.raises(AmountError):
        parse_cents("99999999999999.99")


def test_cents_json_safe_range_stays_int():
    assert cents_json(12345) == 12345
    assert cents_json(None) is None
    assert cents_json(0) == 0


def test_cents_json_large_becomes_string():
    big = JS_SAFE + 1
    assert cents_json(big) == str(big)
    assert cents_json(-big) == str(-big)
