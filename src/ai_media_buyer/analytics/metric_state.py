"""Metric availability states.

A conversion count is only CONFIRMED_ZERO when the platform reported the
action breakdown for a complete, attribution-mature day and the action was
absent or zero. Everything else that is not a real number is one of the
non-OK states, and any non-OK state blocks performance-based pausing and
winner promotion.
"""
from __future__ import annotations

OK = "OK"
CONFIRMED_ZERO = "CONFIRMED_ZERO"
MISSING = "MISSING"
UNSUPPORTED = "UNSUPPORTED"
NULL = "NULL"
DELAYED_ATTRIBUTION = "DELAYED_ATTRIBUTION"
INCOMPLETE_DAY = "INCOMPLETE_DAY"
REPORTING_ERROR = "REPORTING_ERROR"
INVALID = "INVALID"

USABLE = {OK, CONFIRMED_ZERO}
STATES = (OK, CONFIRMED_ZERO, MISSING, UNSUPPORTED, NULL, DELAYED_ATTRIBUTION, INCOMPLETE_DAY, REPORTING_ERROR, INVALID)


def usable(state: str | None) -> bool:
    return (state or OK) in USABLE


def row_state(row: dict) -> str:
    """Worst state across the row's conversion fields."""
    states = (row.get("metric_states") or {})
    for s in (REPORTING_ERROR, INVALID, INCOMPLETE_DAY, DELAYED_ATTRIBUTION, MISSING, UNSUPPORTED, NULL):
        if s in states.values():
            return s
    return OK
