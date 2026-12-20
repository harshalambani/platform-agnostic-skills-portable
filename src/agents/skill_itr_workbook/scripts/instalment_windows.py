"""
instalment_windows.py -- ITR-33: the dates on which an advance-tax payment is taken as advance tax.

One rule, in one place. Inside a financial year a payment counts as advance tax when it is dated

  * 1 to 15 June, 1 to 15 September or 1 to 15 December of the year the FY starts, or
  * any day of March (1 to 31) of the year the FY ends.

A payment dated anywhere else in the year is HELD: it is not counted as advance tax until the user
ticks it in the Advance Tax paid list (it may be last year's self-assessment tax booked to the
advance-tax account).
"""
from __future__ import annotations

from datetime import date

#: (month, last day of the month that counts) for the three mid-year instalments.
_MID_YEAR_WINDOWS = ((6, 15), (9, 15), (12, 15))

HELD_REASON = (
    "outside an instalment window; may be last year's self-assessment tax; "
    "tick it in the Advance Tax paid list to count it as advance tax"
)
HELD_TITLE = "Held: outside an instalment window"
CONFIRMED_NOTE = "confirmed in the Advance Tax paid list"


def in_instalment_window(d: date, fy_start_year: int) -> bool:
    """True when a payment dated ``d`` falls in an instalment window of the FY that starts in
    ``fy_start_year`` (1-15 Jun/Sep/Dec of that year, all of March of the next)."""
    if d.year == fy_start_year:
        return any(d.month == m and d.day <= last for m, last in _MID_YEAR_WINDOWS)
    if d.year == fy_start_year + 1:
        return d.month == 3
    return False
