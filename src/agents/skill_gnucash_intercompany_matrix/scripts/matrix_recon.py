#!/usr/bin/env python3
"""
matrix_recon.py -- OPTIONAL all-family intercompany matrix. DIRECT mode, no LLM.

Reconciles EVERY unordered pair among N GnuCash books by reusing the pairwise
engine (reconcile_intercompany.reconcile), then rolls the results up into one
workbook:

    Matrix          -- owner x owner grid of the balance difference per pair
    Pairs           -- one row per pair (balances, difference, counts, status)
    All Exceptions  -- every unmatched item across all pairs, with best hint

Pairs with no mutual contra accounts are reported as "n/a" (not an error).

Run standalone:
    python matrix_recon.py OUT.xlsx BOOK1 BOOK2 [BOOK3 ...] \
        [--period "FY 2025-26" | --start YYYY-MM-DD --end YYYY-MM-DD] [--tol 7]

Exit codes: 0 = every reconciled pair ties, 2 = at least one out of balance /
has exceptions, 1 = error.
"""
from __future__ import annotations

import argparse
import sys
from itertools import combinations
from pathlib import Path

# Reuse the pairwise engine from the sibling skill's scripts folder.
# DBT-01: put the folder that holds the `agents` package on sys.path (see agents/_paths.py).
try:
    import sys as _sys
    from pathlib import Path as _Path
    _dbt_root = next((_p for _p in _Path(__file__).resolve().parents
                      if (_p / "agents" / "_paths.py").is_file()), None)
    if _dbt_root is not None and str(_dbt_root) not in _sys.path:
        _sys.path.insert(0, str(_dbt_root))
except Exception:  # noqa: BLE001 - never stop a script from starting
    pass
from agents import _paths  # noqa: E402
_paths.ensure_scripts("skill_gnucash_intercompany")
_paths.ensure_scripts("skill_gnucash_intercompany_matrix")

from reconcile_intercompany import reconcile, derive_owner_and_fy  # noqa: E402


def run_matrix(paths: list[str], period: str = "", start: str = "",
               end: str = "", tol_days: int = 7) -> dict:
    """Reconcile every unordered pair. Returns a dict for the workbook writer."""
    owners = [derive_owner_and_fy(Path(p))[0] for p in paths]
    pair_results: list[dict] = []
    fy_label = ""
    for (ia, pa), (ib, pb) in combinations(list(enumerate(paths)), 2):
        entry = {"ia": ia, "ib": ib, "a_owner": owners[ia], "b_owner": owners[ib]}
        try:
            res = reconcile(pa, pb, period, start, end, tol_days)
            entry.update(ok=True, res=res)
            entry["a_owner"] = res["book_a"].owner
            entry["b_owner"] = res["book_b"].owner
            owners[ia], owners[ib] = entry["a_owner"], entry["b_owner"]
            fy_label = fy_label or res["fy_label"]
        except Exception as e:  # noqa: BLE001  -- no mutual contra, bad period, etc.
            # "No contra account" is the one expected reason a pair has nothing
            # to compare (two entities that do not lend to each other). Anything
            # else -- a file that cannot be read, no period -- is unreadable.
            kind = "no_contra" if str(e).startswith("No contra account") else "unreadable"
            entry.update(ok=False, err=str(e), kind=kind)
        pair_results.append(entry)
    return {
        "paths": paths, "owners": owners, "pairs": pair_results,
        "fy_label": fy_label or period or "(period undetermined)",
        "tol_days": tol_days,
    }


def unreadable_pairs(m: dict) -> list[dict]:
    """Pairs that failed for a reason other than having no mutual contra."""
    return [p for p in m["pairs"] if not p.get("ok") and p.get("kind") != "no_contra"]


def none_compared(m: dict) -> bool:
    """True when not a single pair was actually reconciled."""
    return not any(p.get("ok") for p in m["pairs"])


def pair_name(p: dict) -> str:
    return f"{p['a_owner']} <-> {p['b_owner']}"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="All-family intercompany matrix")
    ap.add_argument("out_xlsx")
    ap.add_argument("books", nargs="+")
    ap.add_argument("--period", default="")
    ap.add_argument("--start", default="")
    ap.add_argument("--end", default="")
    ap.add_argument("--tol", type=int, default=7)
    args = ap.parse_args(argv)

    if len(args.books) < 2:
        print("ERROR: need at least two .gnucash books.", file=sys.stderr)
        return 1

    m = run_matrix(args.books, args.period, args.start, args.end, args.tol)

    from matrix_report import write_matrix_workbook
    write_matrix_workbook(m, args.out_xlsx)

    ok = [p for p in m["pairs"] if p.get("ok")]
    na = [p for p in m["pairs"] if not p.get("ok")]
    out_of_balance = [p for p in ok if p["res"]["difference"] != 0]
    with_exc = [p for p in ok if p["res"]["a_exc"] or p["res"]["b_exc"]]

    print(f"Inter-entity matrix  [{m['fy_label']}]  --  {len(m['paths'])} books, "
          f"{len(m['pairs'])} pairs")
    for p in ok:
        r = p["res"]
        tie = "TIES" if r["difference"] == 0 else f"OUT by {r['difference']:,.2f}"
        print(f"  {p['a_owner']:<22} <-> {p['b_owner']:<22} "
              f"matched={len(r['pairs']):>2} exc={len(r['a_exc'])}/{len(r['b_exc'])}  {tie}")
    unreadable = unreadable_pairs(m)
    for p in na:
        label = "UNREADABLE" if p in unreadable else "n/a"
        print(f"  {p['a_owner']:<22} <-> {p['b_owner']:<22} {label} ({p['err']})")
    print(f"Summary: {len(ok)} reconciled, {len(na)} n/a, "
          f"{len(out_of_balance)} out of balance, {len(with_exc)} with exceptions")
    for p in unreadable:
        print(f"UNREADABLE PAIR: {pair_name(p)} -- {p['err']}")
    if none_compared(m):
        print("ERROR: no pair could be compared -- this is NOT a clean run.")
    print(f"Workbook: {args.out_xlsx}")

    if none_compared(m):
        return 1
    if unreadable:
        return 2
    return 0 if (not out_of_balance and not with_exc) else 2


if __name__ == "__main__":
    sys.exit(main())
