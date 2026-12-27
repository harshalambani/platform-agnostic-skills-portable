"""
instalment_windows.py -- ITR-33: the dates on which an advance-tax payment is taken as advance tax.

One rule, in one place. Inside a financial year a payment counts as advance tax when it is dated

  * 1 to 15 June, 1 to 15 September or 1 to 15 December of the year the FY starts, or
  * any day of March (1 to 31) of the year the FY ends.

ITR-34: these are the built-in due dates. A tax rules file with other due dates moves the
windows: from the 1st of the month to the due date, and for the last one to 31 March.

A payment dated anywhere else in the year is HELD: it is not counted as advance tax until the user
ticks it in the Advance Tax paid list (it may be last year's self-assessment tax booked to the
advance-tax account).
"""
from __future__ import annotations

from datetime import date

from interest_234 import BUILTIN_TERMS

HELD_REASON = (
    "outside an instalment window; may be last year's self-assessment tax; "
    "tick it in the Advance Tax paid list to count it as advance tax"
)
HELD_TITLE = "Held: outside an instalment window"
CONFIRMED_NOTE = "confirmed in the Advance Tax paid list"


def in_instalment_window(d: date, fy_start_year: int, terms=None) -> bool:
    """True when a payment dated ``d`` falls in an instalment window of the FY that starts in
    ``fy_start_year`` (built-in: 1-15 Jun/Sep/Dec of that year, all of March of the next)."""
    from agents import fin_year  # noqa: PLC0415

    dues = (terms or BUILTIN_TERMS).due_dates(fy_start_year)
    if any(due.replace(day=1) <= d <= due for due in dues[:3]):
        return True
    return dues[3].replace(day=1) <= d <= fin_year.year_end(fy_start_year)
