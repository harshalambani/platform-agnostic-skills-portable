"""Text that comes from outside (a bank or card description, a party name, a scrip)
stays text when a file the app wrote is opened in a spreadsheet program.

A text that starts with = + - or @ would be run as a formula by Excel. This module
holds the one place that handles it, for both file kinds:

  * CSV files: ``writer`` / ``DictWriter`` put one apostrophe in front of such a text
    when writing; ``DictReader`` takes that one apostrophe off again when reading, so
    the program always works with the exact original text (matching, learned rules
    and duplicate checks see no apostrophe).
  * Excel workbooks (openpyxl): ``put`` / ``save_text_workbook`` store such a text as
    text with Excel's own "quote prefix" flag. The value in the cell is NOT changed;
    Excel shows it as text and keeps it out of formula handling.

A single amount such as "-1234.50", "+500" or "-5.00Cr" is not touched, so amounts
keep their leading sign. Standard library only (openpyxl is used only when given).
"""
from __future__ import annotations

import csv
import re
from typing import Any

# One single amount: optional sign, optional Rs / INR / rupee sign, digits with commas,
# optional decimals, optional Cr / Dr, optional %. The white space around the optional
# Cr / Dr sits inside one optional group, so two white-space runs never stand next to
# each other and matching runs in linear time.
_AMOUNT = re.compile(
    r"[+-]?\s*(?:(?:rs\.?|inr|\u20b9)\s*)?"
    r"(?:[0-9][0-9,]*(?:\.[0-9]*)?|\.[0-9]+)"
    r"(?:\s*(?:cr|dr))?\s*%?",
    re.IGNORECASE,
)
_TRIGGERS = ("=", "+", "-", "@")


def needs_guard(value: Any) -> bool:
    """True when a text would be run as a formula by a spreadsheet program."""
    if not isinstance(value, str):
        return False
    text = value.lstrip()
    if not text or text[0] not in _TRIGGERS:
        return False
    if not any(ch.isalnum() for ch in text[1:]):
        return False
    return _AMOUNT.fullmatch(text.rstrip()) is None


def safe_cell(value: Any) -> Any:
    """The value with one apostrophe in front when it needs a guard, else unchanged."""
    return "'" + value if needs_guard(value) else value


def plain_cell(value: Any) -> Any:
    """Take off the one apostrophe safe_cell added. Only when the rest needs a guard."""
    if isinstance(value, str) and value.startswith("'") and needs_guard(value[1:]):
        return value[1:]
    return value


class writer:  # noqa: N801 - drop-in for csv.writer
    """csv.writer with every cell passed through safe_cell."""

    def __init__(self, f, *args, **kwargs):
        self._w = csv.writer(f, *args, **kwargs)
        self.dialect = self._w.dialect

    def writerow(self, row):
        return self._w.writerow([safe_cell(c) for c in row])

    def writerows(self, rows):
        for row in rows:
            self.writerow(row)


class DictWriter(csv.DictWriter):
    """csv.DictWriter with every cell passed through safe_cell."""

    def _dict_to_list(self, rowdict):
        return [safe_cell(v) for v in super()._dict_to_list(rowdict)]


class DictReader(csv.DictReader):
    """csv.DictReader that takes the guard apostrophe off again (see plain_cell)."""

    def __next__(self):
        row = super().__next__()
        for key, value in list(row.items()):
            if isinstance(value, list):
                row[key] = [plain_cell(v) for v in value]
            else:
                row[key] = plain_cell(value)
        return row


# ----- openpyxl workbooks -------------------------------------------------------


class Formula(str):
    """Marks a text the app itself means as a formula (put stores it as a formula)."""


def _starts_like_formula(value: Any) -> bool:
    """openpyxl stores any text starting with "=" as a formula, whatever follows."""
    return isinstance(value, str) and value.startswith("=")


def _store_as_text(cell, value: str) -> None:
    cell.value = value
    cell.data_type = "s"
    cell.quotePrefix = True


def put(cell, value: Any) -> None:
    """Set an openpyxl cell. A Formula stays a formula; any other text that needs a
    guard is stored as text (value unchanged, quote prefix set)."""
    if isinstance(value, Formula):
        cell.value = str(value)
    elif needs_guard(value) or _starts_like_formula(value):
        _store_as_text(cell, value)
    else:
        cell.value = value


def save_text_workbook(wb, path) -> None:
    """Save a workbook that holds no formulas: every text cell that needs a guard is
    stored as text, then the file is written."""
    for ws in wb.worksheets:
        for row in ws.iter_rows():
            for cell in row:
                if isinstance(cell.value, str) and (
                        needs_guard(cell.value) or _starts_like_formula(cell.value)):
                    _store_as_text(cell, cell.value)
    wb.save(path)
