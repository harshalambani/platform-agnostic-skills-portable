#!/usr/bin/env python3
"""
GnuCash Reconciler Agent (Phase 4 lite).
Read-only comparison of CSV vs GnuCash.
Flags: duplicates and missing transactions. Balance gaps are not checked in this step.
"""

import json
import re
from pathlib import Path
from typing import Dict, List, Tuple, Optional, Any
from datetime import datetime, timedelta
from collections import defaultdict
import logging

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
from agents import safe_cells  # noqa: E402
from agents.gnc_book import GncBookUnreadable, read_xml_root  # noqa: E402,F401

logger = logging.getLogger(__name__)

# ============================================================================
# GNUCASH PARSING (reuse from Phase 3)
# ============================================================================

def parse_gnucash_for_reconcile(file_path: str, account_filter: Optional[str] = None) -> Dict[str, Any]:
    """Parse GnuCash and extract transactions for specified account."""
    root = read_xml_root(file_path)

    # Extract accounts
    accounts = {}
    for elem in root.iter():
        if elem.tag.endswith('account'):
            acc_id = None
            acc_name = None
            acc_parent = None
            acc_type = None
            for child in elem:
                if child.tag.endswith('}id'):
                    acc_id = child.text
                elif child.tag.endswith('}name'):
                    acc_name = child.text
                elif child.tag.endswith('}parent'):
                    acc_parent = child.text
                elif child.tag.endswith('}type'):
                    # GnuCash account type: BANK, CASH, ASSET, INCOME, EXPENSE, ...
                    acc_type = child.text
            if acc_id and acc_name:
                accounts[acc_id] = {
                    'name': acc_name,
                    'parent_id': acc_parent,
                    'type': acc_type,
                }

    # Build account paths
    def get_path(acc_id: str) -> str:
        acc = accounts[acc_id]
        if acc['parent_id'] and acc['parent_id'] in accounts:
            parent_path = get_path(acc['parent_id'])
            return f"{parent_path}:{acc['name']}" if parent_path else acc['name']
        return acc['name']

    for acc_id in accounts:
        accounts[acc_id]['path'] = get_path(acc_id)

    # Filter by account if specified
    target_acc_ids = None
    if account_filter:
        target_acc_ids = [aid for aid, acc in accounts.items() if acc['path'] == account_filter]

    # Extract transactions
    transactions = []
    for elem in root.iter():
        if elem.tag.endswith('transaction'):
            date_posted = None
            splits_data = []
            txn_desc = ''
            txn_num = ''

            for child in elem:
                if child.tag.endswith('}date-posted'):
                    date_elem = child.find('{http://www.gnucash.org/XML/ts}date')
                    if date_elem is None:
                        date_elem = child.find('date')
                    if date_elem is not None:
                        date_posted = date_elem.text
                elif child.tag.endswith('}description'):
                    txn_desc = safe_cells.plain_cell(child.text) or ''
                elif child.tag.endswith('}num'):
                    # Transaction number — cheque no. or transfer reference
                    txn_num = child.text or ''
                elif child.tag.endswith('}splits'):
                    for split_elem in child:
                        if split_elem.tag.endswith('split') or split_elem.tag == 'split':
                            split_acc = None
                            split_value = None
                            split_memo = ''
                            for sp_child in split_elem:
                                if sp_child.tag.endswith('}account'):
                                    split_acc = sp_child.text
                                elif sp_child.tag.endswith('}value'):
                                    split_value = sp_child.text
                                elif sp_child.tag.endswith('}memo'):
                                    split_memo = sp_child.text or ''
                            if split_acc and split_value:
                                splits_data.append((split_acc, split_value, split_memo))

            # IMP-11: every leg of the transaction, before any account filter,
            # so a split can say what its OTHER legs are.
            all_legs = list(splits_data)
            if date_posted and splits_data:
                # Filter by account if specified. Note: check `account_filter`
                # (was requested at all), not `target_acc_ids` (matched
                # something) -- a filter that matches zero accounts must
                # still exclude every split, not silently fall through to
                # unfiltered behaviour indistinguishable from no filter.
                if account_filter:
                    splits_data = [
                        (acc, val, memo) for acc, val, memo in splits_data
                        if acc in (target_acc_ids or [])
                    ]

                if splits_data:
                    try:
                        txn_date = datetime.strptime(date_posted[:19], '%Y-%m-%d %H:%M:%S')
                        # Transaction-level description + number, available on
                        # every split, so contra reference-matching (NEFT/IMPS/
                        # RTGS/cheque no.) has something to match against.
                        base_desc = ' '.join(p for p in (txn_desc, txn_num) if p)
                        for acc_id, amount_str, split_memo in splits_data:
                            # Parse fraction format
                            if '/' in amount_str:
                                parts = amount_str.split('/')
                                amount = float(parts[0]) / float(parts[1])
                            else:
                                amount = float(amount_str)

                            acc_path = accounts[acc_id]['path'] if acc_id in accounts else acc_id
                            desc = ' '.join(p for p in (base_desc, split_memo) if p)
                            # The other legs (account paths) of this transaction.
                            _skipped_self = False
                            others = []
                            for o_acc, o_val, o_memo in all_legs:
                                if (not _skipped_self and o_acc == acc_id
                                        and o_val == amount_str and o_memo == split_memo):
                                    _skipped_self = True
                                    continue
                                others.append(accounts[o_acc]['path'] if o_acc in accounts else o_acc)
                            transactions.append({
                                'date': txn_date.strftime('%Y-%m-%d'),
                                'amount': amount,
                                'account': acc_path,
                                'description': desc,
                                'other_accounts': others,
                                # IMP-15 4b: the book Num, kept as TEXT (leading zeros stay)
                                'num': txn_num.strip(),
                            })
                    except Exception as e:
                        logger.warning(f"Failed to parse transaction: {e}")

    return {
        'accounts': accounts,
        'transactions': transactions,
        'account_filter': account_filter,
    }


# ============================================================================
# CSV PARSING
# ============================================================================

def parse_csv(file_path: str) -> List[Dict[str, Any]]:
    """Parse normalized CSV from Phase 1."""
    rows = []
    with open(file_path, 'r', encoding='utf-8') as f:
        reader = safe_cells.DictReader(f)
        for i, row in enumerate(reader, start=2):  # Start at 2 (skip header)
            rows.append({
                'row_num': i,
                'date': row.get('Date', ''),
                'txn_id': row.get('Transaction ID', ''),
                'description': row.get('Description', ''),
                'account': row.get('Account', ''),
                'deposit': float(row.get('Deposit', 0) or 0),
                'withdrawal': float(row.get('Withdrawal', 0) or 0),
                'balance': float(row.get('Balance', 0) or 0),
                'currency': row.get('Currency', 'INR'),
            })
    return rows


# ============================================================================
# RECONCILIATION LOGIC
# ============================================================================

def extract_key(description: str) -> str:
    """Extract stable key from description for matching."""
    if not description:
        return ""
    # UPI VPA
    if '@' in description:
        import re
        match = re.search(r'(\d+-\d+@\w+|[\w\.\-]+@[\w\.]+)', description)
        if match:
            return match.group(1).lower()
    # NEFT/IMPS
    if description.startswith('NEFT') or description.startswith('IMPS'):
        parts = description.split('-')
        if len(parts) > 2:
            return '-'.join(parts[1:3]).strip()
    # Fallback: first 40 chars
    return description[:40].strip()


def is_reference_num(num: str) -> bool:
    """IMP-15 4b: a Num is usable as a reference only if it has a non-zero digit and is at
    least 4 chars. (It must also sit on exactly one book transaction; the caller checks that.)"""
    s = str(num or '').strip()
    return len(s) >= 4 and any(c in '123456789' for c in s)


def format_ref_flagged_rows(rows) -> str:
    """Rows kept in the file whose bank ref matches a book entry with a different amount.
    rows = (date, description). No amounts or refs are printed."""
    rows = list(rows)
    if not rows:
        return ""
    out = [f"**Same bank ref as a book entry but a different amount - check before import "
           f"(kept in the file): {len(rows)} row(s)**"]
    for d, desc in rows:
        out.append(f"- {d} | {str(desc)[:40]}")
    return chr(10).join(out)


def reconcile(csv_rows: List[Dict], gnucash_data: Dict) -> Tuple[List[Dict], Dict]:
    """Compare CSV rows to GnuCash transactions."""
    gnucash_txns = gnucash_data['transactions']

    # Build GnuCash index: (date, amount, key) → count
    gnucash_index = defaultdict(list)
    for txn in gnucash_txns:
        key = extract_key("")  # Placeholder since GnuCash doesn't store description
        # For now, index by (date, amount) only
        index_key = (txn['date'], round(txn['amount'], 2))
        gnucash_index[index_key].append(txn)

    # Reconcile each CSV row
    report = []
    matched_count = 0
    duplicate_count = 0
    consumed_count = 0
    new_count = 0

    # IMP-16: one-to-one. Each book entry accounts for at most one statement
    # row; once used it is gone, so rows beyond the number of matching book
    # entries stay New and are offered.
    # IMP-15 4b (AC 2.2 = A, S.1): a statement Ref / Cheque No that equals a book Num AND
    # whose amount is identical to the paisa is definite: left out, and it consumes its book
    # entry, so the date + amount fallback below can never count the same entry again. Text
    # compare, leading zeros kept. A Num is only a REFERENCE if it has a non-zero digit, is
    # at least 4 chars and sits on exactly ONE book transaction in the scoped account;
    # placeholders ("0", all zeros, short text) are not references and go straight to the
    # one-to-one date + amount fallback. Same reference, different amount: NOT consumed, the
    # row stays in the file and is flagged. Two different real references are two payments.
    num_count = defaultdict(int)
    for txn in gnucash_txns:
        if txn.get('num'):
            num_count[txn['num']] += 1
    by_num = {txn['num']: txn for txn in gnucash_txns
              if txn.get('num') and is_reference_num(txn['num']) and num_count[txn['num']] == 1}

    def _cents(v):
        return int(round(float(v) * 100))

    num_hit = {}
    ref_flag = {}
    for pos, csv_row in enumerate(csv_rows):
        ref = str(csv_row.get('txn_id') or '').strip()
        cand = by_num.get(ref) if ref and is_reference_num(ref) else None
        if cand is None:
            continue
        amount = csv_row['deposit'] - csv_row['withdrawal']
        if _cents(amount) == _cents(cand['amount']):
            num_hit[pos] = cand
            by_num.pop(ref)
            for key_list in gnucash_index.values():           # consumed for the fallback too
                if any(x is cand for x in key_list):
                    key_list[:] = [x for x in key_list if x is not cand]
        else:
            ref_flag[pos] = True                              # kept, flagged, entry not consumed

    for pos, csv_row in enumerate(csv_rows):
        amount = csv_row['deposit'] - csv_row['withdrawal']
        index_key = (csv_row['date'], round(amount, 2))
        ref = str(csv_row.get('txn_id') or '').strip()
        row_has_ref = bool(ref) and is_reference_num(ref)

        if pos in num_hit:
            used = num_hit[pos]
            consumed_count += 1
            matched_count += 1
            status = "Match"
            details = f"Found in {used['account']} (same bank ref and amount)"
        else:
            avail = [x for x in gnucash_index.get(index_key, [])
                     if not (row_has_ref and x.get('num') in by_num and x['num'] != ref)]
            if avail:
                n_avail = len(avail)
                used = avail[0]
                gnucash_index[index_key] = [x for x in gnucash_index[index_key] if x is not used]
                consumed_count += 1          # no book entry is counted twice
                if n_avail == 1:
                    status = "Match"
                    details = f"Found in {used['account']}"
                    matched_count += 1
                else:
                    status = "Duplicate"
                    details = f"{n_avail} matching transactions in GnuCash (one used)"
                    duplicate_count += 1
            else:
                status = "New"
                details = "Not in GnuCash (ready to import)"
                new_count += 1
                if ref_flag.get(pos):
                    details = ("same bank ref as a book entry but a different amount - "
                               "check before import")

        report.append({
            'row_num': csv_row['row_num'],
            'date': csv_row['date'],
            'description': csv_row['description'][:50],
            'amount': f"{amount:.2f}",
            'status': status,
            'details': details,
            'ref_flag': bool(ref_flag.get(pos)) and status == "New",
        })

    summary = {
        'csv_rows': len(csv_rows),
        'matched': matched_count,
        'duplicates': duplicate_count,
        'new': new_count,
        'missing': len(gnucash_txns) - consumed_count,  # Approximate
        # DBT-05: this step runs no balance check, so the field is None (not 0, which
        # would read as "checked, none found"). The pipeline runs its own opening-balance
        # check. TODO: implement here if the CSV carries a Balance column.
        'balance_gaps': None,
        'actions': []
    }

    if duplicate_count > 0:
        summary['actions'].append(f"Review {duplicate_count} potential duplicates before import")
    if new_count > 0:
        summary['actions'].append(f"{new_count} new transactions ready to import")
    if summary['balance_gaps'] is None:
        summary['actions'].append("Balance gaps are not checked in this step")

    return report, summary


def format_withheld_rows(rows) -> str:
    """IMP-16: the rows left out because the book already holds them, one per line
    (date, amount, short description) under a heading. rows = (date, amount, description)."""
    rows = list(rows)
    if not rows:
        return ""
    out = [f"**Already in the book (left out): {len(rows)} row(s)**"]
    for d, a, desc in rows:
        out.append(f"- {d} | {a} | {str(desc)[:40]}")
    return chr(10).join(out)


# ============================================================================
# IMP-11: own transfers already booked from the OTHER bank's statement
# ============================================================================

BOOKED_TRANSFER_TOLERANCE_DAYS = 2


def _strip_root_path(path: str) -> str:
    prefix = 'Root Account:'
    return path[len(prefix):] if path.startswith(prefix) else path


def match_booked_own_transfers(
    csv_rows: List[Dict],
    scoped_data: Dict,
    target_bank_account: str,
    date_tolerance: int = BOOKED_TRANSFER_TOLERANCE_DAYS,
) -> List[Dict]:
    """Find statement rows whose own-transfer leg is ALREADY in the target
    account of the book, dated up to ``date_tolerance`` days off.

    Importing the first bank's statement booked BOTH legs of every transfer
    between the two banks. The second bank's statement can date the same
    transfer a day or two differently, so the exact (date, amount) dedup misses
    it and importing would book it twice. Nothing is dropped here: the caller
    sets the matched rows aside UNTICKED for the user to confirm.

    ``scoped_data`` is parse_gnucash_for_reconcile(book, account_filter=target)
    (its splits carry ``other_accounts``). Rules:
      * same absolute amount and same direction (a statement debit pairs with a
        book outflow from the target account);
      * the book split sits in the TARGET account, within +/- tolerance days.
        It may be dated BEFORE the statement's first row (it is not scoped by
        the statement period), e.g. across the financial-year boundary;
      * every other leg of the book transaction is an own BANK account (never
        an expense / income / liability / cash leg);
      * ONE-TO-ONE: a book split pairs with at most one statement row and a row
        with at most one split. Nearest date first; an exact tie is paired in
        statement order and the reason says so.
    A same-date (exact) pair consumes its split first. That is the existing
    dedup's job, so it is not reported here; it is what stops one book leg from
    also claiming a neighbouring day's row.

    Returns one dict per matched row: row_idx (0-based into csv_rows), amount,
    book_date, other_account, other_label, days_off, pre_period, tie, reason.
    """
    data = scoped_data or {}
    target_norm = _norm_account_path(target_bank_account)
    splits = [t for t in data.get('transactions', [])
              if _norm_account_path(t.get('account', '')) == target_norm]
    if not csv_rows or not splits:
        return []
    bank_paths = {
        _norm_account_path(acc['path'])
        for acc in data.get('accounts', {}).values()
        if 'path' in acc and _is_bank_account(acc)
        and (acc.get('type') or '').upper() != 'CASH'
    }

    def own_other(split) -> Optional[str]:
        others = split.get('other_accounts') or []
        if not others:
            return None
        norm = [_norm_account_path(o) for o in others]
        if any(n == target_norm or n not in bank_paths for n in norm):
            return None
        return others[0]

    row_info = []
    for r in csv_rows:
        amt = round(float(r.get('deposit', 0) or 0) - float(r.get('withdrawal', 0) or 0), 2)
        row_info.append((amt, _parse_date(r.get('date', ''))))
    first_date = min((d for _a, d in row_info if d), default=None)

    split_info = [(round(t['amount'], 2), _parse_date(t['date']), own_other(t), t)
                  for t in splits]

    cands = []   # (distance, row_idx, split_idx)
    for ri, (amt, rd) in enumerate(row_info):
        if amt == 0 or rd is None:
            continue
        for si, (samt, sd, other, _t) in enumerate(split_info):
            if samt != amt or sd is None:
                continue
            dist = abs((sd - rd).days)
            if dist == 0:
                cands.append((0, ri, si))
            elif dist <= date_tolerance and other is not None:
                cands.append((dist, ri, si))
    cands.sort(key=lambda c: (c[0], c[1], c[2]))

    used_rows: set = set()
    used_splits: set = set()
    out: List[Dict] = []
    for dist, ri, si in cands:
        if ri in used_rows or si in used_splits:
            continue
        tie = any(d == dist and ((r2 == ri and s2 != si and s2 not in used_splits)
                                 or (s2 == si and r2 != ri and r2 not in used_rows))
                  for d, r2, s2 in cands)
        used_rows.add(ri)
        used_splits.add(si)
        if dist == 0:
            continue
        amt, _rd = row_info[ri]
        _a, sd, other, t = split_info[si]
        label = other.split(':')[-1]
        reason = (f"Already booked from {label} statement: book entry {t['date']} "
                  f"with {_strip_root_path(other)} ({dist} day{'s' if dist != 1 else ''} off)")
        if tie:
            reason += "; equally close to another entry, paired in statement order"
        out.append({
            'row_idx': ri,
            'amount': amt,
            'book_date': t['date'],
            'other_account': _strip_root_path(other),
            'other_label': label,
            'days_off': dist,
            'pre_period': bool(first_date and sd < first_date),
            'tie': tie,
            'reason': reason,
        })
    out.sort(key=lambda m: m['row_idx'])
    return out


# ============================================================================
# CONTRA DETECTION (cross-bank transfer matching)
# ============================================================================

_REF_PATTERNS = [
    # NEFT ref: "NEFT CR-SBIN0000TBU-..." or "NEFT-N123-..."
    re.compile(r'NEFT[\s\-]*(?:CR|DR)?[\s\-]*([A-Z]{4}\d{7,})', re.IGNORECASE),
    # IMPS ref: "IMPS-123456789012-..." or "IMPS/P2A/123456789"
    re.compile(r'IMPS[\s\-/]*(?:P2[AP][\s\-/]*)?(\d{9,})', re.IGNORECASE),
    # RTGS ref: "RTGS-UTIBR..."
    re.compile(r'RTGS[\s\-]*([A-Z]{4}[A-Z0-9]{10,})', re.IGNORECASE),
    # FT-CR / FT-DR: "FT - CR 0012345678901..."
    re.compile(r'FT[\s\-]*(?:CR|DR)[\s\-]*(\d{10,})', re.IGNORECASE),
]


def _extract_transfer_refs(description: str) -> set:
    """Extract NEFT/IMPS/RTGS/FT reference IDs from a transaction description."""
    refs = set()
    for pat in _REF_PATTERNS:
        for m in pat.finditer(description):
            refs.add(m.group(1).upper())
    return refs


def _parse_date(date_str: str) -> Optional[datetime]:
    """Parse a date string (YYYY-MM-DD or DD/MM/YYYY) into a datetime."""
    if not date_str:
        return None
    try:
        if '/' in date_str:
            parts = date_str.split('/')
            if len(parts) == 3:
                d, m, y = parts
                if len(y) == 2:
                    y = '20' + y
                return datetime(int(y), int(m), int(d))
        return datetime.strptime(date_str[:10], '%Y-%m-%d')
    except (ValueError, IndexError):
        return None


def _norm_account_path(path: str) -> str:
    """Lowercase an account path and drop a leading 'Root Account:' prefix so
    paths from different sources (with/without the prefix) compare equal."""
    p = (path or "").lower()
    prefix = "root account:"
    return p[len(prefix):] if p.startswith(prefix) else p


def _is_bank_account(acc: Dict) -> bool:
    """True if a parsed GnuCash account is a bank account for contra purposes.

    A contra transfer can only settle in another bank account, so we accept an
    account when GnuCash types it BANK or CASH, or when it lives under a
    'Cash and Bank' branch of the tree (covers books that model bank accounts
    as plain ASSET accounts). Investments, receivables, income, expense, etc.
    are all rejected.
    """
    acct_type = (acc.get('type') or '').upper()
    if acct_type in ('BANK', 'CASH'):
        return True
    return 'cash and bank' in (acc.get('path') or '').lower()


# PIPE-09: narration wording that says "this is my own transfer" -- only used
# to break ties between rows competing for one counterpart transaction.
_OWN_TRANSFER_NARRATION_RE = re.compile(
    r'\b(?:xfer|transfer|trf|trfr)\s+to\s+self\b|\bself\s+(?:xfer|transfer|trf)\b'
    r'|\bown\s+account\b|\bIFT\b', re.IGNORECASE)


_UNRESOLVED_COUNTER_RE = re.compile(
    r'imbalance|orphan|suspense|unspecified|clearing|in[\s\-]*transit', re.IGNORECASE)


def _counter_can_be_this_bank(txn: Dict, target_norm: str) -> bool:
    """BNK-09: True when a book entry in another account may be the other leg of
    a transfer with the importing bank. No recorded counter-accounts (older
    parse) => unknown, keep the old behaviour. Otherwise the counter must be the
    importing bank itself, or only unresolved-holding accounts (Imbalance,
    Orphan, Suspense...). A real counter-account (another bank, Cash, a
    category) means the entry belongs to something else."""
    others = txn.get('other_accounts')
    if not others:
        return True
    norm = [_norm_account_path(o) for o in others]
    if any(n == target_norm for n in norm):
        return True
    return all(_UNRESOLVED_COUNTER_RE.search(n) for n in norm)


def detect_contra_entries(
    csv_rows: List[Dict],
    gnucash_data: Dict,
    target_bank_account: str,
    date_tolerance: int = 2,
) -> List[Dict]:
    """
    Detect cross-bank contra entries (transfers that appear in both banks).

    For each CSV row, searches GnuCash transactions in OTHER bank accounts
    for an opposite-sign match within ±date_tolerance days.

    Args:
        csv_rows:   Canonical CSV rows with Date, Description, Deposit, Withdrawal.
        gnucash_data:  Output from parse_gnucash_for_reconcile() (no account filter).
        target_bank_account:  Full path of the bank being imported (e.g.
                              "Assets:Current Assets:Cash and Bank:HDFC Bank - 15791...")
        date_tolerance:  Days of tolerance for date matching (default 2).

    Returns:
        List of dicts, one per contra match found:
        {
            "row_idx": int,          # 0-based index into csv_rows
            "contra_account": str,   # GnuCash account path of the other side
            "contra_amount": float,  # Amount in the other account
            "contra_date": str,      # Date of the GnuCash transaction
            "confidence": str,       # "high" (ref match) or "medium" (amount+date only)
            "reason": str,           # Human-readable explanation
        }
    """
    if not csv_rows or not gnucash_data.get('transactions'):
        return []

    # A contra (cross-bank transfer) can only land in another *bank* account.
    # Build the set of account paths that qualify as bank accounts, using the
    # GnuCash account type (BANK/CASH) OR membership in a "Cash and Bank"
    # branch of the tree. This replaces the old loose keyword match on
    # ('bank','cash','asset','current'), which also matched investments,
    # receivables and every other account under Assets: — the false-positive
    # source. See parse_gnucash_for_reconcile() for the 'type'/'path' fields.
    bank_paths = {
        acc['path']
        for acc in gnucash_data.get('accounts', {}).values()
        if 'path' in acc and _is_bank_account(acc)
    }
    if not bank_paths:
        # No account metadata (older parse) — nothing we can trust as a bank.
        return []

    # Normalise the target bank path for exclusion. gnucash_bank_account is
    # passed with the "Root Account:" prefix stripped, but transaction account
    # paths keep it — normalise both sides so the target is actually excluded.
    target_norm = _norm_account_path(target_bank_account)

    # IMP-13: own BANK accounts (CASH excluded, as in match_booked_own_transfers).
    own_bank_norm = {
        _norm_account_path(acc['path'])
        for acc in gnucash_data.get('accounts', {}).values()
        if 'path' in acc and _is_bank_account(acc)
        and (acc.get('type') or '').upper() != 'CASH'
    }

    def _is_complete_own_transfer(txn: Dict) -> bool:
        """True when the book entry is ALREADY a transfer between two own bank
        accounts, neither of them the importing bank: its account is an own
        bank (checked by the caller) and every other leg is too. Such an entry
        cannot be the counterpart of this statement's row, so flagging it is a
        false POSSIBLE. No recorded other legs => unknown => not skipped."""
        others = txn.get('other_accounts') or []
        if not others:
            return False
        if _norm_account_path(txn.get('account', '')) not in own_bank_norm:
            return False
        norm = [_norm_account_path(o) for o in others]
        return all(n in own_bank_norm and n != target_norm for n in norm)

    other_txns = []
    for txn in gnucash_data['transactions']:
        acct = txn.get('account', '')
        # Skip transactions in the target bank account (dup-check territory)
        if _norm_account_path(acct) == target_norm:
            continue
        # Only real bank accounts can be the other side of a transfer
        if acct not in bank_paths:
            continue
        # IMP-13: already a complete own transfer between two other banks
        if _is_complete_own_transfer(txn):
            continue
        # BNK-09: a book entry that already has a real counter-account (another
        # bank, Cash, an expense...) is somebody else's transfer or spend, not
        # the other leg of THIS bank's row. Same amount + a nearby date in a
        # shared account (e.g. Cash booked from another bank) proves nothing.
        # It can only be our counterpart when its counter-account is this bank,
        # or is a holding account for a leg that was never resolved.
        if not _counter_can_be_this_bank(txn, target_norm):
            continue
        other_txns.append(txn)

    if not other_txns:
        return []

    # Index by (date, opposite_amount) for fast lookup
    # Also build a date-range index for ±tolerance matching
    gc_by_date_amt = defaultdict(list)
    for txn in other_txns:
        dt = _parse_date(txn['date'])
        if dt:
            amt = round(txn['amount'], 2)
            gc_by_date_amt[(txn['date'], amt)].append(txn)

    # PIPE-09: ONE-TO-ONE. A counterpart transaction is claimed by at most one
    # statement row. Gather every (row, counterpart) candidate inside the date
    # tolerance, rank them, and assign greedily: a reference match first (the
    # strongest evidence), then the SAME date, then the nearest date, then
    # narration evidence of an own-account transfer, then statement line order.
    # A row that loses its counterpart is simply not flagged against it.
    pairs = []
    for idx, row in enumerate(csv_rows):
        deposit = float(row.get('Deposit', 0) or 0)
        withdrawal = float(row.get('Withdrawal', 0) or 0)
        csv_amount = deposit - withdrawal  # +ve = deposit, -ve = withdrawal
        if csv_amount == 0:
            continue
        contra_amount = round(-csv_amount, 2)   # opposite sign in the other bank
        csv_date = _parse_date(row.get('Date', ''))
        if not csv_date:
            continue
        desc = row.get('Description', '') or ''
        csv_refs = _extract_transfer_refs(desc)
        own_ev = 0 if _OWN_TRANSFER_NARRATION_RE.search(desc) else 1
        for day_offset in range(0, date_tolerance + 1):
            for delta in ([timedelta(days=0)] if day_offset == 0
                          else [timedelta(days=day_offset), timedelta(days=-day_offset)]):
                check_date = (csv_date + delta).strftime('%Y-%m-%d')
                for ci, cand in enumerate(gc_by_date_amt.get((check_date, contra_amount), [])):
                    high = bool(csv_refs and (csv_refs & _extract_transfer_refs(
                        cand.get('description', ''))))
                    pairs.append(((0 if high else 1, day_offset, own_ev, idx,
                                   check_date, ci), idx, cand, high, csv_amount))

    pairs.sort(key=lambda t: t[0])
    claimed_rows: set = set()
    claimed_txns: set = set()
    found = {}
    for _key, idx, cand, high, csv_amount in pairs:
        if idx in claimed_rows or id(cand) in claimed_txns:
            continue
        claimed_rows.add(idx)
        claimed_txns.add(id(cand))
        found[idx] = (cand, "high" if high else "medium", csv_amount)

    contras = []
    for idx in sorted(found):
        best_match, best_confidence, csv_amount = found[idx]
        direction = "from" if csv_amount > 0 else "to"
        # high (reference/cheque match) => confirmed, safe to auto-book as a
        # bank-to-bank transfer. medium (amount+date only) => possible, a
        # hint the user reviews; it never overrides the mapper's account.
        status = "confirmed" if best_confidence == "high" else "possible"
        verb = "Transfer" if status == "confirmed" else "Possible transfer"
        contras.append({
            "row_idx": idx,
            "contra_account": best_match['account'],
            "contra_amount": best_match['amount'],
            "contra_date": best_match['date'],
            "confidence": best_confidence,
            "status": status,
            "reason": (
                f"{verb} {direction} {best_match['account'].split(':')[-1]} "
                f"({best_match['date']}, ₹{abs(best_match['amount']):,.2f})"
            ),
        })

    return contras


# ============================================================================
# OUTPUT
# ============================================================================

def write_report(output_path: str, report: List[Dict]) -> None:
    """Write reconciliation report to CSV."""
    with open(output_path, 'w', newline='', encoding='utf-8') as f:
        writer = safe_cells.writer(f)
        writer.writerow(['Row', 'Date', 'Description', 'Amount', 'Status', 'Details'])
        for row in report:
            writer.writerow([
                row['row_num'],
                row['date'],
                row['description'],
                row['amount'],
                row['status'],
                row['details'],
            ])


def write_summary(output_path: str, summary: Dict) -> None:
    """Write summary JSON."""
    with open(output_path, 'w') as f:
        json.dump(summary, f, indent=2)


# ============================================================================
# MAIN AGENT
# ============================================================================

class GnuCashReconcilerAgent:
    def invoke(self, normalized_csv: str, gnucash_file: str,
               account_filter: Optional[str] = None, **kwargs) -> Dict[str, Any]:
        """Reconcile CSV against GnuCash."""

        logger.info(f"Parsing GnuCash: {gnucash_file}")
        gnucash_data = parse_gnucash_for_reconcile(gnucash_file, account_filter)

        logger.info(f"Parsing CSV: {normalized_csv}")
        csv_rows = parse_csv(normalized_csv)

        logger.info(f"Reconciling {len(csv_rows)} CSV rows against {len(gnucash_data['transactions'])} GnuCash txns")
        report, summary = reconcile(csv_rows, gnucash_data)

        # Output
        output_dir = Path(kwargs.get('output_dir', 'outputs'))
        output_dir.mkdir(parents=True, exist_ok=True)

        report_file = output_dir / "reconciliation_report.csv"
        summary_file = output_dir / "reconciliation_summary.json"

        write_report(str(report_file), report)
        write_summary(str(summary_file), summary)

        logger.info(f"Wrote report to {report_file}")
        logger.info(f"Wrote summary to {summary_file}")

        return {
            'success': True,
            'report_file': str(report_file),
            'summary_file': str(summary_file),
            'summary': summary,
        }


if __name__ == '__main__':
    import argparse
    logging.basicConfig(level=logging.INFO)

    parser = argparse.ArgumentParser(description='GnuCash Reconciler')
    parser.add_argument('--normalized-csv', required=True, help='CSV from Phase 1')
    parser.add_argument('--gnucash-file', required=True, help='GnuCash file')
    parser.add_argument('--account-filter', help='Account to reconcile')
    parser.add_argument('--output-dir', default='outputs', help='Output directory')

    args = parser.parse_args()

    agent = GnuCashReconcilerAgent()
    result = agent.invoke(
        normalized_csv=args.normalized_csv,
        gnucash_file=args.gnucash_file,
        account_filter=args.account_filter,
        output_dir=args.output_dir,
    )

    print(json.dumps(result, indent=2))


# ---------------------------------------------------------------------------
# PA Skills UI entry point
# ---------------------------------------------------------------------------

def run(
    normalized_csv: str,
    gnucash_file: str,
    output_path: str,
    config_path: str = None,
    model_override: str = None,
) -> str:
    """
    Run the reconciler from the PA Skills UI.

    Args:
        normalized_csv: Path to canonical 8-col CSV (output from ICICI/HSBC/BoB skills).
        gnucash_file:   Path to .gnucash book. Must be closed in GnuCash.
        output_path:    Path for the reconciliation report CSV.
        config_path:    Unused.
        model_override: Unused.

    Returns:
        Human-readable result string for the UI.
    """
    from pathlib import Path

    out_path = Path(output_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    # Summary written alongside the report
    summary_path = out_path.with_suffix('.summary.json')

    gnucash_data = parse_gnucash_for_reconcile(gnucash_file, None)
    csv_rows = parse_csv(normalized_csv)
    report, summary = reconcile(csv_rows, gnucash_data)
    write_report(str(out_path), report)
    write_summary(str(summary_path), summary)

    matched    = summary.get('matched', 0)
    new_txns   = summary.get('new', 0)
    duplicates = summary.get('duplicates', 0)
    missing    = summary.get('missing', 0)
    total_csv  = len(csv_rows)

    return (
        f"Reconciled **{total_csv} CSV rows** against "
        f"**{len(gnucash_data.get('transactions', []))} GnuCash transactions**.\n\n"
        f"- Matched (already in GnuCash): {matched}\n"
        f"- New (will be imported): {new_txns}\n"
        f"- Duplicates (skip these): {duplicates}\n"
        f"- Missing from CSV: {missing}\n\n"
        f"Report saved to `{out_path.name}`. "
        f"Summary saved to `{summary_path.name}`."
    )
