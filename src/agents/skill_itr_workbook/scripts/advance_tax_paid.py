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

ITR-33: a line may also carry "confirmed" (true/false) and "reason". Fill from
book writes a payment dated OUTSIDE an instalment window (see
instalment_windows.py) as a HELD line: source "book", "confirmed": false and a
reason. A held line is not counted as advance tax anywhere until it is ticked
(confirmed true). A missing "confirmed" reads as false, so old files load
unchanged. Fill from book keeps a tick when it re-writes the same payment.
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
import instalment_windows as iw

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
    out = {"date": d.isoformat(), "amount": amount, "source": source}
    if "confirmed" in line:
        out["confirmed"] = bool(line["confirmed"])
    if line.get("reason"):
        out["reason"] = str(line["reason"])
    return out


def is_held(line: dict) -> bool:
    """A payment filled from the book that lies outside an instalment window (it carries a reason)."""
    return bool(line.get("reason")) and line.get("source") == BOOK


def is_counted(line: dict) -> bool:
    """True when the line counts as advance tax: every line does, except a held one that is not ticked."""
    return (not is_held(line)) or bool(line.get("confirmed"))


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
    """The list as (date, signed amount) pairs, the form the estimate reads. A held line that is
    not ticked is left out."""
    return [(date.fromisoformat(x["date"]), x["amount"])
            for x in load_paid(entity_name, fy, data_root) if is_counted(x)]


def confirmed_pairs(lines: list[dict]) -> list[tuple]:
    """(date, amount) of every ticked held line: what confirms a held payment in the ITR Workbook."""
    return [(date.fromisoformat(x["date"]), x["amount"]) for x in lines if is_held(x) and x.get("confirmed")]


def held_lines(lines: list[dict]) -> list[dict]:
    return [x for x in lines if is_held(x)]


def _tokens(held: list[dict]) -> list[str]:
    """One token per held line: date, amount and the line's place among equal ones, so two equal
    payments are two boxes."""
    seen: dict = {}
    out = []
    for x in held:
        k = (x["date"], round(x["amount"], 2))
        n = seen.get(k, 0)
        seen[k] = n + 1
        out.append(f"{k[0]}|{k[1]:.2f}|{n}")
    return out


def held_choices(lines: list[dict]) -> tuple[list[tuple], list[str]]:
    """((label, token) per held line, tokens of the ticked ones), for the screen's check boxes."""
    held = held_lines(lines)
    toks = _tokens(held)
    choices = [(f"{x['date']}  {x['amount']:,.2f}  -- {x['reason']}", t) for x, t in zip(held, toks)]
    return choices, [t for x, t in zip(held, toks) if x.get("confirmed")]


def save_confirmations(
    entity_name: str, fy: str, ticked: list[str], data_root: str | Path | None = None,
) -> tuple[int, list[str]]:
    """Tick exactly the held lines named in `ticked` (tokens from held_choices) and untick the rest.
    Returns (how many are ticked, tokens that match no held line now -- ignored). Nothing else in the
    list changes."""
    lines = load_paid(entity_name, fy, data_root)
    held = held_lines(lines)
    toks = _tokens(held)
    wanted = set(ticked or [])
    for x, t in zip(held, toks):
        x["confirmed"] = t in wanted
    _write(entity_name, fy, lines, data_root, stored_windows(entity_name, fy, data_root))
    return sum(1 for x in held if x["confirmed"]), sorted(wanted - set(toks))


def stored_windows(entity_name: str, fy: str, data_root: str | Path | None = None) -> tuple | None:
    """ITR-34: the payment windows (in words) the last Fill from book used, when a tax rules file
    with other terms was in use; None when nothing is stored (the built-in windows). Read-only."""
    path = _path_for(entity_name, fy, data_root)
    try:
        stored = json.loads(path.read_text(encoding="utf-8"))["windows"]
        return tuple(str(x) for x in stored)
    except (OSError, ValueError, KeyError, TypeError):
        return None


def marks_are_old(entity_name: str, fy: str, lines: list[dict], terms, data_root: str | Path | None = None) -> bool:
    """ITR-34: True when the list has a line from the book and was filled with other payment windows
    than the rules file of the year gives now. Read-only: no mark is ever changed here."""
    if not any(x["source"] == BOOK for x in lines):
        return False
    used = stored_windows(entity_name, fy, data_root) or iw.BUILTIN_TERMS.payment_window_parts()
    return used != terms.payment_window_parts()


def _write(entity_name: str, fy: str, lines: list[dict], data_root, windows: tuple | None = None) -> Path:
    path = _path_for(entity_name, fy, data_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    body = {
        "v": PAID_VERSION, "entity": (entity_name or "").strip(), "fy": fy,
        "payments": sorted(lines, key=lambda x: (x["date"], x["source"], x["amount"])),
    }
    if windows:
        body["windows"] = list(windows)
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
    return _write(entity_name, fy, keep + new, data_root, stored_windows(entity_name, fy, data_root))


@dataclass
class FillResult:
    added: list = field(default_factory=list)      # book lines now in the list (date, amount)
    skipped: list = field(default_factory=list)    # book lines matching a manual line (date, amount)
    replaced: int = 0                              # earlier book lines that were swapped out
    held: list = field(default_factory=list)       # book lines outside an instalment window (date, amount)
    kept_ticks: int = 0                            # held lines that stayed ticked


def fill_from_book(
    entity_name: str, fy: str, book_lines: list[tuple], data_root: str | Path | None = None,
    terms=None,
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
    fy_start_year = int(fy[:4])
    # ITR-33: a tick survives a re-fill of the same payment (one earlier tick per payment).
    ticks = [x for x in existing if is_held(x) and x.get("confirmed")]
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
        line = {"date": d.isoformat(), "amount": amount, "source": BOOK}
        if not iw.in_instalment_window(d, fy_start_year, terms):
            tick = next((t for t in ticks
                         if t["date"] == line["date"] and abs(t["amount"] - amount) <= _AMOUNT_TOLERANCE), None)
            if tick is not None:
                ticks.remove(tick)
                result.kept_ticks += 1
            line["confirmed"] = tick is not None
            line["reason"] = iw.HELD_REASON
            result.held.append((d, amount))
        new_book.append(line)
        result.added.append((d, amount))
    windows = terms.payment_window_parts() if terms is not None and terms.differs else None
    _write(entity_name, fy, manual + new_book, data_root, windows)
    return result
