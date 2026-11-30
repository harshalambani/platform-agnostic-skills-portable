"""
advance_tax_paid.py -- the shared advance-tax-paid list (LEG-15 PR 1).

There is ONE list of advance tax paid per entity and per financial year, and
every Advance Tax estimate for that entity and year reads it. It is stored in
Data/advance_tax/paid/<key>.json (a sub-folder, so it never shows up in the
list of saved estimates, which reads Data/advance_tax/*.json).

Each line is {"date": "YYYY-MM-DD", "amount": <signed number>, "source": "manual" | "book"}.
A payment is a plus number; a refund or reversal is a minus number and takes
the total down -- it is never counted as a payment.

Rules the module keeps:
  * Nothing is written on a read. load_paid / payments never touch the disk
    except to read.
  * Fill from book replaces only the lines whose source is "book". A book
    entry with the same date and the same amount as a manual line is skipped
    (and reported), so the same payment is never in the list twice.
  * Manual lines are never changed by a fill.
  * Every write goes to a temporary file in the same folder and is then
    moved over the real file in one step.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import advance_tax as adv

PAID_VERSION = 1
MANUAL, BOOK = "manual", "book"

# Same rule the Advance Tax tab applies to a saved-estimate name (a plain file
# name: no separators, no leading dot, bounded length).
_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._-]{0,119}$")
_FY_RE = re.compile(r"^\d{4}-\d{2}$")
_AMOUNT_TOLERANCE = 0.005


def paid_dir(data_root: str | Path | None = None) -> Path:
    return adv._estimate_dir(data_root) / "paid"


def paid_key(entity_name: str, fy: str) -> str:
    """File key for one entity and year: the entity name (trimmed, case
    ignored) joined to the year. Raises ValueError for a name or year that
    cannot be a plain file name -- nothing is ever written outside the paid
    folder."""
    entity = (entity_name or "").strip().casefold()
    if not entity:
        raise ValueError("Enter the entity name first; the paid list is kept per entity and year.")
    if not _FY_RE.match(fy or ""):
        raise ValueError(f"Financial year {fy!r} is not in the form 2025-26.")
    key = f"{entity}__{fy}"
    if not _KEY_RE.match(key):
        raise ValueError(
            "The entity name can use letters, digits, spaces, dot, dash and underscore only, "
            "so the paid list can be saved under it."
        )
    return key


def _path_for(entity_name: str, fy: str, data_root) -> Path:
    return paid_dir(data_root) / f"{paid_key(entity_name, fy)}.json"


def _check_line(line: dict) -> dict:
    d = date.fromisoformat(str(line["date"]))
    amount = round(float(line["amount"]), 2)
    source = line.get("source")
    if source not in (MANUAL, BOOK):
        raise ValueError(f"Unknown source {source!r} in a paid-list line.")
    return {"date": d.isoformat(), "amount": amount, "source": source}


def load_paid(entity_name: str, fy: str, data_root: str | Path | None = None) -> list[dict]:
    """The lines of the shared list, oldest first; [] when nothing was saved.
    Read-only."""
    path = _path_for(entity_name, fy, data_root)
    if not path.is_file():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        lines = [_check_line(x) for x in raw["payments"]]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ValueError(f"The paid list for this entity and year could not be read ({exc}).") from exc
    return sorted(lines, key=lambda x: (x["date"], x["source"], x["amount"]))


def payments(entity_name: str, fy: str, data_root: str | Path | None = None) -> list[tuple]:
    """The list as (date, signed amount) pairs, the form the estimate reads."""
    return [(date.fromisoformat(x["date"]), x["amount"]) for x in load_paid(entity_name, fy, data_root)]


def _write(entity_name: str, fy: str, lines: list[dict], data_root) -> Path:
    path = _path_for(entity_name, fy, data_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    body = {
        "v": PAID_VERSION, "entity": (entity_name or "").strip(), "fy": fy,
        "payments": sorted(lines, key=lambda x: (x["date"], x["source"], x["amount"])),
    }
    fd, tmp_name = tempfile.mkstemp(prefix=path.stem + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(body, indent=2))
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return path


def save_manual(
    entity_name: str, fy: str, manual_lines: list[tuple], data_root: str | Path | None = None,
) -> Path:
    """Replace the manual lines with `manual_lines` ((date, amount) pairs);
    the "book" lines stay exactly as they are."""
    keep = [x for x in load_paid(entity_name, fy, data_root) if x["source"] == BOOK]
    new = [{"date": d.isoformat(), "amount": round(float(a), 2), "source": MANUAL} for (d, a) in manual_lines]
    return _write(entity_name, fy, keep + new, data_root)


@dataclass
class FillResult:
    added: list = field(default_factory=list)      # book lines now in the list (date, amount)
    skipped: list = field(default_factory=list)    # book lines matching a manual line (date, amount)
    replaced: int = 0                              # earlier book lines that were swapped out


def fill_from_book(
    entity_name: str, fy: str, book_lines: list[tuple], data_root: str | Path | None = None,
) -> FillResult:
    """Make the "book" lines equal `book_lines` ((date, signed amount) pairs
    read from dated advance-tax entries). Earlier "book" lines are replaced;
    manual lines are never touched. A book line whose date and amount equal
    a manual line is left out and reported. Safe to run twice."""
    existing = load_paid(entity_name, fy, data_root)
    manual = [x for x in existing if x["source"] == MANUAL]
    replaced = sum(1 for x in existing if x["source"] == BOOK)

    result = FillResult(replaced=replaced)
    taken = list(manual)            # a manual line can excuse only ONE book line
    new_book: list[dict] = []
    for (d, amount) in book_lines:
        amount = round(float(amount), 2)
        match = next(
            (m for m in taken
             if m["date"] == d.isoformat() and abs(m["amount"] - amount) <= _AMOUNT_TOLERANCE),
            None,
        )
        if match is not None:
            taken.remove(match)
            result.skipped.append((d, amount))
            continue
        new_book.append({"date": d.isoformat(), "amount": amount, "source": BOOK})
        result.added.append((d, amount))
    _write(entity_name, fy, manual + new_book, data_root)
    return result
