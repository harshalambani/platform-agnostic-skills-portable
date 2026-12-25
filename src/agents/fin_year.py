"""The one rule for where a financial year starts and ends.

A year is the whole number in front of its name: 2025 for "2025-26". Unless a
tax rules file says otherwise a year runs from 1 April to 31 March. 1 April is
written here ONCE (``_DEFAULT_START_MONTH``); everything else is worked out.

The rule is the line ``year_starts: "MM-01"`` in the ``meta`` block of a
``tax_rules_*.yaml`` file, next to ``meta.fy``. A year with no such line
follows the nearest earlier year that has one; before the first one it is
1 April. Only the first day of a month is allowed. A rules file that cannot be
read, or that says something else, raises ``YearRuleError`` with the file name
and the value; the rule never falls back to 1 April in silence.

Folders, as in the ITR rules loader: the user's ``Data\\itr\\rules`` first, then
the shipped folder. The first file found for a ``meta.fy`` counts, and counts
whole.

These functions are called for every transaction of a book, so the table of
start months is kept in memory and the files are looked at again (names,
times, sizes) at most once a second; a changed file counts without a restart.
"""
from __future__ import annotations

import re
import sys
import time
from datetime import date, datetime
from pathlib import Path

_DEFAULT_START_MONTH = 4          # the one place 1 April is written
_RECHECK_SECONDS = 1.0
_NAME_RE = re.compile(r"\s*(\d{4})-(\d{2})\s*")
_START_RE = re.compile(r"(0[1-9]|1[0-2])-01")


class YearRuleError(ValueError):
    """A tax rules file says something the year rule cannot use."""


# ---------------------------------------------------------------- folders ---

def shipped_rules_dir() -> Path:
    """The shipped tax rules folder (same rule as canonical_rules_dir() in the
    ITR skill: bundled in a frozen build, bundling/canonical in a checkout)."""
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        return Path(meipass) / "itr" / "rules"
    return Path(__file__).resolve().parents[2] / "bundling" / "canonical" / "itr" / "rules"


def _config_module():
    # Some scripts run as programs of their own with only src on sys.path.
    if not getattr(sys, "frozen", False):
        from agents._paths import ensure_project_root  # noqa: PLC0415
        ensure_project_root()
    try:
        from ui import _config  # noqa: PLC0415
    except ImportError as exc:
        raise YearRuleError(f"cannot find the user's tax rules folder: {exc}") from None
    return _config


def _user_rules_dir() -> Path:
    return _config_module().data_root_dir() / "itr" / "rules"


# ------------------------------------------------------------------ table ---

class _State:
    key = None            # the config path the table was built for
    checked = -1e9        # monotonic time of the last look at the files
    signature = None
    table: dict = {}      # year -> start month, only for files that say year_starts
    error: YearRuleError | None = None


def reset() -> None:
    """Forget the table (tests, and a changed data folder)."""
    _State.key = None
    _State.checked = -1e9
    _State.signature = None
    _State.table = {}
    _State.error = None


def _fy_year(text) -> int | None:
    if not isinstance(text, str):
        return None
    m = _NAME_RE.fullmatch(text)
    if not m or (int(m.group(1)) + 1) % 100 != int(m.group(2)):
        return None
    return int(m.group(1))


def _files(dirs) -> list[Path]:
    out = []
    for d in dirs:
        if d.is_dir():
            out += sorted(d.glob("tax_rules_*.yaml"))
    return out


def _build(files: list[Path]) -> dict:
    from agents.yaml_cache import load_yaml_file  # noqa: PLC0415
    table: dict[int, int] = {}
    seen: set = set()
    for p in files:
        try:
            raw = load_yaml_file(p)
        except Exception as exc:  # noqa: BLE001 - any read or parse failure
            raise YearRuleError(f"cannot read the tax rules file {p.name}: {exc}") from None
        meta = raw.get("meta") if isinstance(raw, dict) else None
        meta = meta if isinstance(meta, dict) else {}
        fy_text = meta.get("fy")
        year = _fy_year(fy_text)
        has_rule = "year_starts" in meta
        if has_rule and year is None:
            raise YearRuleError(f"{p.name}: year_starts needs a usable meta.fy "
                                f"(found {fy_text!r}), for example fy: \"2028-29\"")
        if year is None:
            continue
        if has_rule:
            value = meta["year_starts"]
            if not isinstance(value, str) or not _START_RE.fullmatch(value):
                raise YearRuleError(f"{p.name}: year_starts {value!r} is not the first day of a "
                                    "month; write it as \"MM-01\", for example \"01-01\"")
        if year in seen:
            continue                      # the first file for a year counts, whole
        seen.add(year)
        if has_rule:
            table[year] = int(meta["year_starts"][:2])
    return table


def _table() -> dict:
    config = _config_module()
    # A different data folder (the config path, or a stand-in for data_root_dir
    # in a test) means a new look at once.
    key = (str(config.PORTABLE_CONFIG_PATH), id(config.data_root_dir))
    now = time.monotonic()
    if key == _State.key and now - _State.checked < _RECHECK_SECONDS:
        if _State.error is not None:
            raise _State.error
        return _State.table
    dirs = [_user_rules_dir(), shipped_rules_dir()]
    files = _files(dirs)
    sig = []
    for p in files:
        try:
            st = p.stat()
            sig.append((str(p), st.st_mtime_ns, st.st_size))
        except OSError:
            sig.append((str(p), -1, -1))
    sig = tuple(sig)
    _State.checked = now
    if key == _State.key and sig == _State.signature:
        if _State.error is not None:
            raise _State.error
        return _State.table
    _State.key, _State.signature = key, sig
    try:
        _State.table, _State.error = _build(files), None
    except YearRuleError as exc:
        _State.table, _State.error = {}, exc
        raise
    return _State.table


def _governing(y: int):
    """(year of the file that rules year y, its start month), or (None, 4)."""
    table = _table()
    earlier = [k for k in table if k <= y]
    if not earlier:
        return None, _DEFAULT_START_MONTH
    k = max(earlier)
    return k, table[k]


# ------------------------------------------------------------ the dates ---

def year_start(y: int) -> date:
    return date(y, _governing(y)[1], 1)


def year_end(y: int) -> date:
    return date.fromordinal(year_start(y + 1).toordinal() - 1)


def bounds(y: int) -> tuple[date, date]:
    return year_start(y), year_end(y)


def start_year_of(d) -> int:
    """The year a date or datetime belongs to."""
    if isinstance(d, datetime):
        d = d.date()
    return d.year if d >= year_start(d.year) else d.year - 1


def start_year_of_text(text) -> int | None:
    """Year of a "YYYY-MM..." text (year and month are enough), None if unreadable."""
    try:
        y, m = int(str(text)[0:4]), int(str(text)[5:7])
        return start_year_of(date(y, m, 1))
    except (ValueError, TypeError):
        return None


_MONTH_NAMES = ("January", "February", "March", "April", "May", "June", "July",
                "August", "September", "October", "November", "December")


def day_month_text(d: date, short: bool = False) -> str:
    """"31 March" (or "31 Mar" when short): a date written without its year,
    always in English, whatever the machine's language."""
    month = _MONTH_NAMES[d.month - 1]
    return f"{d.day} {month[:3] if short else month}"


def start_year_for_screens(d) -> int:
    """Like start_year_of, but a bad rules file gives the default year instead of
    an error: the screens must open (and list their years) even then. A run that
    needs the dates of a year still stops with the message."""
    try:
        return start_year_of(d)
    except YearRuleError:
        if isinstance(d, datetime):
            d = d.date()
        return d.year if d >= date(d.year, _DEFAULT_START_MONTH, 1) else d.year - 1


# ------------------------------------------------------------ the names ---

def name(y: int) -> str:
    return f"{y}-{(y + 1) % 100:02d}"


def parse_name(text) -> int:
    m = _NAME_RE.fullmatch(text or "")
    if not m or (int(m.group(1)) + 1) % 100 != int(m.group(2)):
        raise ValueError(f"financial year {text!r} is not in 'YYYY-YY' form (e.g. 2025-26)")
    return int(m.group(1))


# --------------------------------------------------- months and quarters ---

def months(y: int) -> list[str]:
    first, last = bounds(y)
    out, cur = [], (first.year, first.month)
    while cur <= (last.year, last.month):
        out.append(f"{cur[0]:04d}-{cur[1]:02d}")
        cur = (cur[0] + (cur[1] // 12), cur[1] % 12 + 1)
    return out


def _month_start(ym: str) -> date:
    return date(int(ym[:4]), int(ym[5:7]), 1)


def quarters(y: int) -> list[tuple[date, date]]:
    """Three months each from the year's first day; the last may be shorter."""
    ms = months(y)
    end = year_end(y)
    out = []
    for i in range(0, len(ms), 3):
        first = _month_start(ms[i])
        nxt = ms[i + 3] if i + 3 < len(ms) else None
        last = date.fromordinal(_month_start(nxt).toordinal() - 1) if nxt else end
        out.append((first, last))
    return out


def quarter_of(d) -> int:
    if isinstance(d, datetime):
        d = d.date()
    y = start_year_of(d)
    first = year_start(y)
    return ((d.year - first.year) * 12 + d.month - first.month) // 3 + 1


# ------------------------------------------------------- standard or not ---

def is_standard(y: int) -> bool:
    return year_start(y) == date(y, 4, 1) and year_end(y) == date(y + 1, 3, 31)


def moved_by(y: int) -> str | None:
    """None for a standard year, else which rules file moved it."""
    if is_standard(y):
        return None
    k, month = _governing(y)
    if k is not None and month != 4:
        return f"the rules file for {name(k)}"
    k2, _m = _governing(y + 1)
    return f"the rules file for {name(k2)}" if k2 is not None else None
