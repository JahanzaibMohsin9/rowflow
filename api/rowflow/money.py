"""Exact money parsing. Amounts are validated decimal strings turned into
integer cents. No float, no silent rounding, no nonfinite values.
"""

import re

# JSON numbers are only safe for JS consumers up to 2**53 - 1; larger
# monetary integers cross the wire as strings.
JS_SAFE = 2**53 - 1
MAX_ABS_CENTS = 10**15  # 10 trillion units in a single amount is unsupported

# Supported report currencies (all with two minor-unit digits) and their
# display symbols. BRL stays the default for the sample and existing runs.
CURRENCIES: dict[str, str] = {"BRL": "R$", "USD": "$", "EUR": "€", "GBP": "£"}
DEFAULT_CURRENCY = "BRL"

_AMOUNT = re.compile(r"^[+-]?[0-9]{1,15}(?:\.[0-9]{1,2})?$")


class AmountError(ValueError):
    """Raised with a safe message; the caller adds row/column context."""


def parse_cents(text: str) -> int:
    """Parse an exact decimal string with at most two fraction digits."""
    if not isinstance(text, str):
        raise AmountError("amount must be text")
    s = text.strip()
    if not _AMOUNT.fullmatch(s):
        raise AmountError(
            "amount must be a plain number with a dot separator and at most"
            " two decimals (examples: 239.39, 75, -12.50)"
        )
    negative = s.startswith("-")
    s = s.lstrip("+-")
    whole, _, frac = s.partition(".")
    cents = int(whole) * 100 + int(frac.ljust(2, "0") or "0")
    if negative:
        cents = -cents
    if abs(cents) > MAX_ABS_CENTS:
        raise AmountError("amount is too large to represent exactly")
    return cents


def cents_json(cents: int | None) -> int | str | None:
    """Serialize cents; switches to string beyond the JS safe range."""
    if cents is None:
        return None
    return cents if abs(cents) <= JS_SAFE else str(cents)


def format_cents(cents: int | None, currency: str = DEFAULT_CURRENCY) -> str:
    """Plain-text money for terminals and logs, exact from integer cents.
    None (no payment records) prints as NULL, never as zero."""
    if cents is None:
        return "NULL"
    symbol = CURRENCIES.get(currency, currency + " ")
    if currency == "BRL":
        symbol += " "
    sign = "-" if cents < 0 else ""
    units, frac = divmod(abs(cents), 100)
    return f"{sign}{symbol}{units:,}.{frac:02d}"
