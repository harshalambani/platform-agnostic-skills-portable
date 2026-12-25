"""
later_book.py -- ITR-31 Part B: what the NEXT year's book holds after the filing year ended.

A year-end copy makes the next financial year's book a copy of the filing year's book plus new entries,
with the same account guids. So the next book, read up to its latest entry, shows

  * self-assessment tax paid after 31 March (added to Taxes Paid, shown with dates),
  * advance tax dated after 31 March (listed for review only: never added, never an instalment), and
  * income-side postings dated after 31 March that look late-booked or large (a review list only).

Everything here is read-only. No next book, or a file that is not there or cannot be read, gives one
plain line and nothing else; it is never an error. Nothing from here is ever added to income.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from agents import fin_year
import book_tree
import configs
import mapping as mapping_engine
import parse_gnucash as pg

#: Income postings dated after the year end are listed for review when they are on a late-booked kind
#: (interest, dividend, partner pay, anything that carries TDS) or are at or above this amount in rupees.
REVIEW_THRESHOLD = 10000.0

#: An income account with postings in at least this many different months of the filing year is ordinary
#: recurring income (salary, rent); the amount rule never lists it.
RECURRING_MONTHS = 6

SAT_TAG = "TAXPAID_SAT"
ADV_TAG = "TAXPAID_ADV"
_LATE_BOOKED_PREFIXES = ("OS_INTEREST", "OS_DIVIDEND", "BUS_REMUNERATION")
_TDS_PREFIX = "TAXPAID_TDS"


@dataclass
class LaterBook:
    path: Path
    fy: str                     # the next financial year's label, e.g. "2025-26"
    book: pg.Book
    latest: date | None         # the latest entry in it
    closes_left_out: int = 0    # entries carrying GnuCash's closing mark, dropped on load


def next_fy(year_key: str) -> str:
    y = int(year_key[:4]) + 1
    return f"{y}-{str(y + 1)[-2:]}"


def _fmt(d: date | None) -> str:
    return f"{d.day} {d.strftime('%b %Y')}" if d else "-"


def load_later_book(entity_key: str | None, year_key: str, entities_path) -> tuple[LaterBook | None, str]:
    """(the next year's book or None, one plain line). Never raises."""
    end = pg.fy_window(year_key)[1]
    nfy = next_fy(year_key)
    none_line = (f"Entries after {_fmt(end)}: the next year's book (FY {nfy}) is not registered, "
                 "so nothing after year end was read.")
    if not entity_key:
        return None, none_line
    try:
        from ui import _book_registry as reg  # noqa: PLC0415 -- same lazy import as book_tree.registered_book
        registered = reg.list_books(entity_key, entities_path=entities_path)
        raw = (registered or {}).get(nfy)
    except Exception:  # noqa: BLE001 -- a malformed entities file means "no next book"
        return None, none_line
    if not raw:
        return None, none_line
    path = Path(raw)
    if not path.is_file():
        return None, (f"Entries after {_fmt(end)}: the next year's book (FY {nfy}) is registered but the "
                      "file is not there, so nothing after year end was read.")
    try:
        book, closing = pg.parse_book_and_closing(path)
    except Exception:  # noqa: BLE001 -- unreadable is a plain line, not a failure of the run
        return None, (f"Entries after {_fmt(end)}: the next year's book (FY {nfy}) could not be read, "
                      "so nothing after year end was read.")
    # A marked close is never a payment and never income: drop it, whatever its date, before anything reads the book.
    kept = [t for t in book.transactions if t.guid not in closing]
    n_closes = len(book.transactions) - len(kept)
    book = pg.Book(accounts=book.accounts, transactions=kept)
    latest = max((t.date_posted for t in book.transactions), default=None)
    line = (f"Entries after {_fmt(end)}: read the next year's book ({path.name}, FY {nfy}), "
            f"latest entry {_fmt(latest)}. Read only.")
    if n_closes:
        line += (f" {n_closes} year-end closing entr{'y' if n_closes == 1 else 'ies'} (GnuCash Close Book) "
                 "in it left out: a close is not a payment and not income.")
    return LaterBook(path=path, fy=nfy, book=book, latest=latest, closes_left_out=n_closes), line


# ---------------------------------------------------------------------------
# B1: tax paid after the year end
# ---------------------------------------------------------------------------

CLOSE_REASON = "looks like a year-end close, not a payment"


def looks_like_close(t, book: pg.Book) -> bool:
    """An UNMARKED entry that looks like a year-end close: dated 31 March, an Income or Expense account
    against an Equity account (the Year-End Close skill's own shape)."""
    if t.date_posted != fin_year.year_end(fin_year.start_year_of(t.date_posted)):
        return False
    kinds = {book.accounts[sp.account_guid].type for sp in t.splits if sp.account_guid in book.accounts}
    return bool(kinds & {"INCOME", "EXPENSE"}) and "EQUITY" in kinds


def _tag_guids(resolved: dict, tag: str) -> set:
    return {g for g, leaf in resolved.items() if leaf.tag == tag}


def tagged_guids(book: pg.Book, as_of: date, entries: dict, tag: str) -> set:
    """Guids of the accounts ``entries`` (the mapping's own entries) tag ``tag``, found with the mapping's
    own nearest-ancestor rule over the book's whole tree INCLUDING accounts with no balance. Never guessed
    from names. Raises if the mapping cannot be applied to this book."""
    tree = book_tree.tree_from_book(book, as_of, keep_zero=True)
    result = mapping_engine.resolve_tree(tree, configs.MappingLoadResult(entries=entries, warnings=[]))
    return {g for g, leaf in result.resolved.items() if leaf.tag == tag}


def tax_postings_after_year_end(later: LaterBook, year_key: str, resolved: dict, tag: str,
                                guids: set | None = None, close_shaped: bool = False) -> list[dict]:
    """Postings on the accounts tagged ``tag`` dated after the filing 31 March (and up to the next 31 March),
    from the next book. ``guids`` overrides the accounts found in ``resolved``.

    ``amount`` is money paid (a payment is plus, a refund or reversal is minus): the raw debit-positive
    split value, which is the "paid" sign for every account type. Sorted by date.

    An entry that looks like a year-end close is left out of the normal answer; with ``close_shaped=True``
    only those are returned, each with a ``reason``."""
    end = pg.fy_window(year_key)[1]
    next_end = pg.fy_window(next_fy(year_key))[1]
    guids = _tag_guids(resolved, tag) if guids is None else guids
    out: list[dict] = []
    for t in later.book.transactions:
        if t.date_posted <= end or t.date_posted > next_end:
            continue
        if looks_like_close(t, later.book) != close_shaped:
            continue
        for sp in t.splits:
            if sp.account_guid in guids:
                acct = later.book.accounts.get(sp.account_guid)
                rec = {"date": t.date_posted, "path": acct.path if acct else sp.account_guid,
                       "description": t.description, "amount": round(float(sp.value), 2)}
                if close_shaped:
                    rec["reason"] = CLOSE_REASON
                out.append(rec)
    out.sort(key=lambda r: (r["date"], r["path"]))
    return out


# ---------------------------------------------------------------------------
# B2: the "dated after year end" review list
# ---------------------------------------------------------------------------

def _recurring_guids(later: LaterBook, year_key: str) -> set:
    start, end = pg.fy_window(year_key)
    months: dict[str, set] = {}
    for t in later.book.transactions:
        if start <= t.date_posted <= end:
            for sp in t.splits:
                months.setdefault(sp.account_guid, set()).add((t.date_posted.year, t.date_posted.month))
    return {g for g, m in months.items() if len(m) >= RECURRING_MONTHS}


def review_income_after_year_end(later: LaterBook, year_key: str, resolved: dict,
                                 threshold: float | None = None) -> list[dict]:
    """Income-side postings after the filing 31 March worth a second look. A list for review only:
    nothing here is added to any income figure.

    Listed when the posting is on a late-booked kind (interest, dividend, partner pay, or a transaction
    that also touches a TDS account), or is at or above ``threshold`` (default REVIEW_THRESHOLD) on an
    income account that is not ordinary recurring income."""
    limit = REVIEW_THRESHOLD if threshold is None else threshold
    end = pg.fy_window(year_key)[1]
    recurring = _recurring_guids(later, year_key)
    tds_guids = {g for g, leaf in resolved.items() if leaf.tag.startswith(_TDS_PREFIX)}
    out: list[dict] = []
    for t in later.book.transactions:
        if t.date_posted <= end or looks_like_close(t, later.book):
            continue
        has_tds = any(sp.account_guid in tds_guids for sp in t.splits)
        for sp in t.splits:
            acct = later.book.accounts.get(sp.account_guid)
            if acct is None or acct.type != "INCOME":
                continue
            amount = round(-float(sp.value), 2)          # a credit to income is income
            if amount == 0:
                continue
            leaf = resolved.get(sp.account_guid)
            tag = leaf.tag if leaf else ""
            if tag.startswith(_LATE_BOOKED_PREFIXES) or has_tds:
                why = "late-booked kind" if not has_tds else "carries TDS"
            elif abs(amount) >= limit and sp.account_guid not in recurring:
                why = f"Rs {limit:,.0f} or more"
            else:
                continue
            out.append({"date": t.date_posted, "path": acct.path, "description": t.description,
                        "amount": amount, "why": why})
    out.sort(key=lambda r: (r["date"], r["path"]))
    return out


@dataclass
class LaterFindings:
    """What the next book adds, ready for the schedule and the sheet."""
    note: str = ""
    sat_paid: list = field(default_factory=list)      # added to Taxes Paid
    adv_review: list = field(default_factory=list)    # listed only
    income_review: list = field(default_factory=list)  # listed only
    threshold: float = REVIEW_THRESHOLD
    sat_guids: set = field(default_factory=set)       # accounts tagged self-assessment tax, incl. zero balance
    sat_close_shaped: list = field(default_factory=list)  # close-shaped, NOT counted (carry a reason)
    adv_close_shaped: list = field(default_factory=list)  # close-shaped, NOT listed as advance tax (reason)


def collect(later: LaterBook | None, note: str, year_key: str, resolved: dict,
            mapping_entries: dict | None = None) -> LaterFindings:
    """``mapping_entries`` (the run's mapping) lets an account with no balance in the filing year be found
    in the next book by the mapping's own rules. Without it only the year's own tagged accounts are used."""
    if later is None:
        return LaterFindings(note=note)
    sat = _tag_guids(resolved, SAT_TAG)
    adv = _tag_guids(resolved, ADV_TAG)
    if mapping_entries:
        try:
            as_of = later.latest or pg.fy_window(year_key)[1]
            sat |= tagged_guids(later.book, as_of, mapping_entries, SAT_TAG)
            adv |= tagged_guids(later.book, as_of, mapping_entries, ADV_TAG)
        except Exception:  # noqa: BLE001 -- said out loud below, never silent
            note += (" The mapping could not be applied to the next year's book, so only accounts that already "
                     "had a balance in the year were looked at for tax paid.")
    sat_close = tax_postings_after_year_end(later, year_key, resolved, SAT_TAG, sat, close_shaped=True)
    adv_close = tax_postings_after_year_end(later, year_key, resolved, ADV_TAG, adv, close_shaped=True)
    n_shaped = sum(1 for t in later.book.transactions if looks_like_close(t, later.book)
                   and t.date_posted > pg.fy_window(year_key)[1])
    if n_shaped:
        note += (f" {n_shaped} unmarked entr{'y' if n_shaped == 1 else 'ies'} dated 31 March look like a "
                 "year-end close (income or expense against capital); not counted as tax paid and not "
                 "listed as income.")
    return LaterFindings(
        note=note, sat_close_shaped=sat_close, adv_close_shaped=adv_close,
        sat_paid=tax_postings_after_year_end(later, year_key, resolved, SAT_TAG, sat),
        adv_review=tax_postings_after_year_end(later, year_key, resolved, ADV_TAG, adv),
        income_review=review_income_after_year_end(later, year_key, resolved),
        sat_guids=sat,
    )
