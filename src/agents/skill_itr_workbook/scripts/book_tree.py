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

``keep_zero=True`` keeps accounts that net to zero too. "Fill from book" uses it so an advance-tax
account whose payments and refunds cancel out still has its dated lines filled.
"""
from __future__ import annotations

from datetime import date
from fractions import Fraction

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
