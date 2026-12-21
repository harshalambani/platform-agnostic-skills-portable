"""
oneoff_items.py -- ITR-32: suggest one-off income items from the book for the Advance Tax screen.

The screen's projection runs each head on at its own pace and takes the typed one-off amount out of
the run rate. This module finds postings in the entity's book that look like one-offs (a bonus inside a
monthly salary account, one large receipt on an account that rarely posts) and lists them as
SUGGESTIONS. Nothing is applied until the user ticks an item and presses the screen's button; ticks are
saved per entity and year in Data/advance_tax/oneoff/<key>.json (same key as the paid list).

A posting is listed when it is income on one of the four heads that have a one-off box (salary,
remuneration, house-property rent, interest), dated from 1 April of the year up to the book's read date,
and either

  * outlier: its amount is at least ONEOFF_MULTIPLE times the median posting on that head (the median over
    the head's postings so far; a head with fewer than MIN_POSTINGS_FOR_OUTLIER postings has no outlier
    arm), or
  * large: its amount is at least ONEOFF_LARGE_LIMIT on an account with postings in fewer than
    RECURRING_MONTHS different months (an account that posts month after month is ordinary income).

Capital gains are never listed here (they already come dated, item by item). Dividend, refund interest
and other-sources "other" have no one-off box and are not listed. A year-end closing entry is skipped.
Read only: the book is never changed.
"""
from __future__ import annotations

import json
import math
import os
import statistics
import tempfile
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import advance_tax as adv
import advance_tax_paid as paid
import parse_gnucash as pg
import schedules as sch
from later_book import RECURRING_MONTHS

ONEOFF_MULTIPLE = 3.0
ONEOFF_LARGE_LIMIT = 100000.0
MIN_POSTINGS_FOR_OUTLIER = 3
ONEOFF_VERSION = 1
_TOLERANCE = 0.005

#: head (the screen's head name) -> the mapping tags whose income accounts feed it
HEAD_TAGS = {
    "salary": ("SALARY_GROSS",),
    "remuneration": ("BUS_REMUNERATION",),
    "rent": ("HP_RENT",),
    "interest": ("OS_INTEREST_SB", "OS_INTEREST_BANK", "OS_INTEREST_NBFC", "OS_INTEREST_EPF_TAXABLE"),
}
HEADS = tuple(HEAD_TAGS)
_TAG_TO_HEAD = {t: h for h, tags in HEAD_TAGS.items() for t in tags}


@dataclass
class OneOffItem:
    date: date
    path: str
    head: str
    amount: float
    why: str


def check_settings(multiple, limit) -> tuple[float, float]:
    """The two limits as numbers, or ValueError with a plain message."""
    try:
        m, lim = float(multiple), float(limit)
    except (TypeError, ValueError) as exc:
        raise ValueError("The outlier multiple and the large limit must be numbers.") from exc
    if not (math.isfinite(m) and m >= 1.0):
        raise ValueError("The outlier multiple must be a number of 1 or more (default 3).")
    if not (math.isfinite(lim) and lim > 0.0):
        raise ValueError("The large limit must be a number above 0 (default 1,00,000).")
    return m, lim


def find_oneoff(
    resolved: dict, book, fy: str, as_of: date,
    multiple: float = ONEOFF_MULTIPLE, limit: float = ONEOFF_LARGE_LIMIT,
) -> list[OneOffItem]:
    """One-off suggestions for the year up to ``as_of``. Sorted by date, then path."""
    multiple, limit = check_settings(multiple, limit)
    if book is None:
        return []
    start, end = pg.fy_window(fy)
    last = min(as_of, end)
    guid_head = {g: _TAG_TO_HEAD[leaf.tag] for g, leaf in resolved.items() if leaf.tag in _TAG_TO_HEAD}
    if not guid_head:
        return []
    postings: list[tuple[date, str, str, float]] = []       # (date, guid, head, income amount)
    months: dict[str, set] = {}
    for txn in book.transactions:
        if not (start <= txn.date_posted <= last):
            continue
        if sch._is_closing_entry(txn, book, end):
            continue
        for sp in txn.splits:
            head = guid_head.get(sp.account_guid)
            acct = book.accounts.get(sp.account_guid)
            if head is None or acct is None or acct.type != "INCOME":
                continue
            amount = round(-float(sp.value), 2)             # a credit to income is income
            if amount <= 0:
                continue
            postings.append((txn.date_posted, sp.account_guid, head, amount))
            months.setdefault(sp.account_guid, set()).add((txn.date_posted.year, txn.date_posted.month))
    amounts_by_head: dict[str, list[float]] = {}
    for _d, _g, head, amount in postings:
        amounts_by_head.setdefault(head, []).append(amount)
    median = {
        h: statistics.median(a) for h, a in amounts_by_head.items() if len(a) >= MIN_POSTINGS_FOR_OUTLIER
    }
    out: list[OneOffItem] = []
    for d, guid, head, amount in postings:
        reasons = []
        if head in median and amount >= multiple * median[head]:
            reasons.append(f"{multiple:g}x usual")
        if amount >= limit and len(months.get(guid, ())) < RECURRING_MONTHS:
            reasons.append("over limit")
        if reasons:
            out.append(OneOffItem(d, book.accounts[guid].path, head, amount, " and ".join(reasons)))
    out.sort(key=lambda i: (i.date, i.path, i.amount))
    return out


# ---------------------------------------------------------------------------
# check-box tokens
# ---------------------------------------------------------------------------

def _tokens(items: list[OneOffItem]) -> list[str]:
    seen: dict = {}
    out = []
    for i in items:
        k = (i.date.isoformat(), i.head, f"{i.amount:.2f}", i.path)
        n = seen.get(k, 0)
        seen[k] = n + 1
        out.append(f"{k[0]}|{k[1]}|{k[2]}|{n}|{k[3]}")
    return out


def parse_token(token: str) -> dict | None:
    """The saved form of a token ({date, head, amount, path}), or None when it is not a valid one."""
    try:
        d, head, amount, _n, path = str(token).split("|", 4)
        rec = {"date": date.fromisoformat(d).isoformat(), "head": head, "amount": round(float(amount), 2),
               "path": path}
    except (ValueError, TypeError):
        return None
    if head not in HEADS or not math.isfinite(rec["amount"]) or rec["amount"] <= 0 or not path:
        return None
    return rec


def choices(items: list[OneOffItem], saved: list[dict], head_labels: dict) -> tuple[list[tuple], list[str], int]:
    """((label, token) per item, tokens of the ticked ones, how many saved ticks matched).

    A saved tick matches one item on date, path and head, amount within half a paisa, one tick for one
    item. Nothing is ticked that was not saved."""
    toks = _tokens(items)
    pool = list(saved)
    ticked: list[str] = []
    for i, t in zip(items, toks):
        for k, s in enumerate(pool):
            if (s["date"] == i.date.isoformat() and s["path"] == i.path and s["head"] == i.head
                    and abs(s["amount"] - i.amount) <= _TOLERANCE):
                ticked.append(t)
                del pool[k]
                break
    rows = [
        (f"{i.date.isoformat()} | {i.path} | {head_labels.get(i.head, i.head)} | {i.amount:,.2f} | {i.why}", t)
        for i, t in zip(items, toks)
    ]
    return rows, ticked, len(ticked)


def sums_by_head(records: list[dict]) -> dict:
    out: dict = {}
    for r in records:
        out[r["head"]] = round(out.get(r["head"], 0.0) + r["amount"], 2)
    return out


# ---------------------------------------------------------------------------
# saved ticks
# ---------------------------------------------------------------------------

def oneoff_dir(data_root: str | Path | None = None) -> Path:
    return adv._estimate_dir(data_root) / "oneoff"


def _path_for(entity_name: str, fy: str, data_root) -> Path:
    return oneoff_dir(data_root) / f"{paid.paid_key(entity_name, fy)}.json"


def load_ticks(entity_name: str, fy: str, data_root: str | Path | None = None) -> list[dict]:
    """The saved ticks for this entity and year; [] when none. ValueError (plain words) when the file
    cannot be read. Read only."""
    path = _path_for(entity_name, fy, data_root)
    if not path.is_file():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        out = []
        for x in raw["items"]:
            rec = {"date": date.fromisoformat(str(x["date"])).isoformat(), "head": str(x["head"]),
                   "amount": round(float(x["amount"]), 2), "path": str(x["path"])}
            if rec["head"] not in HEADS or not math.isfinite(rec["amount"]):
                raise ValueError("unknown head or amount")
            out.append(rec)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ValueError(f"The saved one-off ticks for this entity and year could not be read ({exc}).") from exc
    return out


def save_ticks(entity_name: str, fy: str, records: list[dict], data_root: str | Path | None = None) -> Path:
    """Replace the saved ticks with ``records`` (atomic write)."""
    path = _path_for(entity_name, fy, data_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    body = {"v": ONEOFF_VERSION, "entity": (entity_name or "").strip(), "fy": fy,
            "items": sorted(records, key=lambda r: (r["date"], r["path"], r["amount"]))}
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
