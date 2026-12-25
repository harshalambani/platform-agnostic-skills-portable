"""
book_tree.py -- ITR-30: the balance-sheet account tree, built from the GnuCash book itself.

The same ``parse_eguile.ParsedBalanceSheet`` that the balance-sheet HTML export gives, but worked out
from the parsed book (``parse_gnucash.Book``) up to one date. Read only: nothing here writes to the
book or anywhere else.

What matches the export, on purpose:
  - sections by account type: Assets, Liability, Trading, Equity and RetainedEarnings (Income and
    Expense under it, leaf sections "RetainedEarnings-Income" / "RetainedEarnings-Expense");
  - the root account is left out of every path ("Assets/Cash and Bank/Cash");
  - amounts carry the export's sign (assets positive, everything else credit-positive), via
    ``parse_gnucash.normalize_value``;
  - every node's ``total`` is its own balance plus its children's totals;
  - accounts with nothing in them are left out (``keep_zero=False``), as the export leaves them out;
  - STOCK / MUTUAL accounts carry ``qty`` and ``symbol``.

ITR-31 uses the same reader for the ITR Workbook: ``registered_book`` finds the entity's book for a
year, ``year_coverage`` says what the book holds for the year, and ``imbalance_accounts`` lists the
auto-created Imbalance / Orphan accounts that hold a balance. All read only, all reusable by a
"this year so far" reader.

``keep_zero=True`` keeps accounts that net to zero too. "Fill from book" uses it so an advance-tax
account whose payments and refunds cancel out still has its dated lines filled.
"""
from __future__ import annotations

import re
from datetime import date
from fractions import Fraction
from pathlib import Path

import parse_eguile as pe
import parse_gnucash as pg

_SECTION_BY_TYPE = {
    "INCOME": "RetainedEarnings-Income",
    "EXPENSE": "RetainedEarnings-Expense",
    "EQUITY": "Equity",
    "TRADING": "Trading",
    "LIABILITY": "Liability",
    "CREDIT": "Liability",
    "PAYABLE": "Liability",
}
_TEMPLATE_ROOT_NAME = "Template Root"   # GnuCash's scheduled-transaction root: not part of any report


def tree_from_book(book: pg.Book, as_of: date, *, keep_zero: bool = False) -> pe.ParsedBalanceSheet:
    """The account tree of ``book`` with every posting dated on or before ``as_of``."""
    raw: dict[str, Fraction] = {}
    qty: dict[str, Fraction] = {}
    for t in book.transactions:
        if t.date_posted <= as_of:
            for s in t.splits:
                raw[s.account_guid] = raw.get(s.account_guid, Fraction(0)) + s.value
                qty[s.account_guid] = qty.get(s.account_guid, Fraction(0)) + s.quantity

    kids: dict[str | None, list[pg.Account]] = {}
    for a in book.accounts.values():
        kids.setdefault(a.parent_guid, []).append(a)

    def build(a: pg.Account, depth: int, parent_path: str, section: str):
        path = f"{parent_path}/{a.name}" if parent_path else a.name
        node = pe.AccountNode(guid=a.guid, name=a.name, depth=depth, section=section, path=path)
        built = (build(k, depth + 1, path, section) for k in kids.get(a.guid, []))
        node.children = [c for c in built if c is not None]
        own = pg.normalize_value(raw.get(a.guid, Fraction(0)), a.type)
        if not node.children and abs(own) < 0.005 and not keep_zero:
            return None
        node.balance = own if (not node.children or own) else None
        node.total = own + sum(c.total for c in node.children)
        if a.type in ("STOCK", "MUTUAL"):
            node.qty, node.symbol = float(qty.get(a.guid, 0)), a.commodity_id
        return node

    roots: dict[str, list[pe.AccountNode]] = {}
    for root in book.accounts.values():
        if root.type != "ROOT" or root.name == _TEMPLATE_ROOT_NAME:
            continue
        for a in kids.get(root.guid, []):
            leaf_section = _SECTION_BY_TYPE.get(a.type, "Assets")
            node = build(a, 0, "", leaf_section)
            if node is not None:
                top = "RetainedEarnings" if leaf_section.startswith("RetainedEarnings") else leaf_section
                roots.setdefault(top, []).append(node)

    return pe.ParsedBalanceSheet(
        section_roots=roots, section_totals=_section_totals(roots), imbalance=_imbalance(roots),
    )


def _sum(roots: dict, section: str) -> float:
    return sum(n.total for n in roots.get(section, []))


def _section_totals(roots: dict) -> dict[str, float]:
    """The totals the export prints under its section headings (same keys)."""
    assets, liab = _sum(roots, "Assets"), _sum(roots, "Liability")
    trading, equity = _sum(roots, "Trading"), _sum(roots, "Equity")
    return {
        "Assets Accounts": assets,
        "Liability Accounts": liab,
        "Trading Accounts": trading,
        "Equity Accounts": equity,
        "Equity, Trading, and Liabilities": liab + trading + equity,
        "Retained Earnings": _sum(roots, "RetainedEarnings"),
    }


def _imbalance(roots: dict) -> float:
    t = _section_totals(roots)
    return round(t["Assets Accounts"] - t["Equity, Trading, and Liabilities"] - t["Retained Earnings"], 2)


# ---------------------------------------------------------------------------
# ITR-31: finding the book, and what the book holds for the year
# ---------------------------------------------------------------------------

def without_closing(book: pg.Book, closing: frozenset, day: date) -> tuple[pg.Book, int]:
    """(the book as it stood before the close, how many closing entries were left out).

    Leaves out exactly the transactions that carry GnuCash's own closing mark ("book_closing", set by
    Close Book) AND are dated ``day`` (the filing year's 31 March). Income and expense then read as they
    stood before the close. Closings of EARLIER years stay, so earlier P&L stays closed. An entry is never
    left out by its shape alone. The book object passed in is not changed; nothing is written."""
    kept = [t for t in book.transactions if not (t.guid in closing and t.date_posted == day)]
    return pg.Book(accounts=book.accounts, transactions=kept), len(book.transactions) - len(kept)


def unmarked_closing_shaped(book: pg.Book, closing: frozenset, day: date) -> int:
    """Transactions on ``day`` that look like a close (an Income or Expense account against an Equity
    account) but carry no closing mark. They are KEPT in the tree; the caller warns about them."""
    n = 0
    for t in book.transactions:
        if t.date_posted != day or t.guid in closing:
            continue
        kinds = {book.accounts[sp.account_guid].type for sp in t.splits if sp.account_guid in book.accounts}
        if kinds & {"INCOME", "EXPENSE"} and "EQUITY" in kinds:
            n += 1
    return n


def closing_on_other_days(book: pg.Book, closing: frozenset, year_key: str) -> tuple[int, list[date]]:
    """(how many entries with GnuCash's closing mark are dated inside the year but not on its last day,
    their dates). ``without_closing`` keeps such entries, so the caller has to say so."""
    start, end = pg.fy_window(year_key)
    days = [t.date_posted for t in book.transactions if t.guid in closing and start <= t.date_posted < end]
    return len(days), sorted(set(days))


_IMBALANCE_NAME = re.compile(r"^(Imbalance|Orphan)(-.*)?$", re.IGNORECASE)


def registered_book(entity_key: str | None, fy: str | None, entities_path) -> Path | None:
    """The entity's registered book for exactly ``fy`` (an existing file), else None.

    Same lookup the Advance Tax screen uses, but with an explicit entities file. Never another
    year's book: when the entity has registered books and none is for ``fy`` the answer is None. An
    entity with only the older single ``book:`` entry gets that one. Never raises."""
    if not entity_key or not fy:
        return None
    try:
        from ui import _book_registry as reg  # noqa: PLC0415 -- the same lazy import the other skills use
        found = reg.resolve_book(entity_key, fy, entities_path=entities_path)
        if found is not None:
            registered = reg.list_books(entity_key, entities_path=entities_path)
            if registered and fy not in registered:
                return None
    except Exception:  # noqa: BLE001 -- a malformed entities file means "no book", reported by the caller
        return None
    return found if (found is not None and found.is_file()) else None


def year_coverage(book: pg.Book, fy: str) -> tuple[int, date | None]:
    """(number of postings dated inside the year, the latest of them or None)."""
    inside = pg.fy_transactions(book, fy)
    return len(inside), (max(t.date_posted for t in inside) if inside else None)


def imbalance_accounts(tree: pe.ParsedBalanceSheet) -> list[tuple[str, float]]:
    """[(path, balance), ...] of the Imbalance-* and Orphan-* accounts that hold a balance.

    GnuCash creates these when a posting has no proper account. Nothing sits in them in a clean book."""
    return [(n.path, n.total) for n in tree.all_nodes()
            if not n.children and _IMBALANCE_NAME.match(n.name) and abs(n.total or 0.0) >= 0.005]
