"""Exact USD money handling (BR-3). Amounts are integer cents; no floats anywhere."""

from __future__ import annotations

import re

from .errors import DomainError

MAX_AMOUNT_CENTS = 100_000_000  # $1,000,000.00 sanity cap (spec A7)
_AMOUNT_RE = re.compile(r"^([0-9]{1,7})(?:\.([0-9]{1,2}))?$")


def parse_amount(value: object) -> int:
    """Parse a decimal string like "300", "300.5" or "300.50" into integer cents.

    Rejects non-strings (JSON numbers can carry binary float error), signs, exponents,
    more than two decimals, zero and values above the cap.
    """
    if not isinstance(value, str):
        raise DomainError("VALIDATION_ERROR", "amount must be a decimal string such as \"300.00\"",
                          {"field": "amount"})
    match = _AMOUNT_RE.fullmatch(value.strip())
    if not match:
        raise DomainError(
            "VALIDATION_ERROR",
            "amount must be a positive USD amount with at most 2 decimal places, e.g. \"300.00\"",
            {"field": "amount"},
        )
    whole, frac = match.group(1), (match.group(2) or "")
    cents = int(whole) * 100 + int(frac.ljust(2, "0") or "0")
    if cents <= 0:
        raise DomainError("VALIDATION_ERROR", "amount must be greater than 0.00", {"field": "amount"})
    if cents > MAX_AMOUNT_CENTS:
        raise DomainError("VALIDATION_ERROR", "amount must not exceed 1000000.00", {"field": "amount"})
    return cents


def format_cents(cents: int) -> str:
    """Format integer cents as a plain decimal string: 970000 -> "9700.00"."""
    sign = "-" if cents < 0 else ""
    cents = abs(cents)
    return f"{sign}{cents // 100}.{cents % 100:02d}"
