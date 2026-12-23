"""
build_krc_gnucash.py — Part III of the KR Choksey broker-import skill.

Turn the Part II "Bills" sheet into importable GnuCash multi-split CSVs. Each
Bills row maps to exactly one entry, by Type/Direction:

  Purchase (TRADE, Payable/Dr):
      Dr  <security account>      = Net/Bill Amount   (Shares = +Quantity)
      Cr  <broker account>        = Net/Bill Amount
  SLBM (Type SLBM — the netting game; net proceeds booked as income):
      Dr  <broker account>        = Net/Bill Amount
      Cr  Income from SLBS        = Net/Bill Amount
  Sale (TRADE, Receivable/Cr) — multi-split with FIFO cost basis:
      Dr  <broker account>        = Net/Bill Amount   (sale proceeds)
      Cr  <security account>      = FIFO cost basis    (Shares = -Quantity)
      Cr  Long/Short Term Capital Gain = proceeds - cost basis (per-lot split;
          negative split value = a gain credit, positive = a loss debit)

FIFO cost basis and holding period come from the security's prior purchase lots
in the supplied .gnucash book (and any earlier purchase in this same run).
Lots held strictly longer than `long_term_threshold_months` (config) are Long
Term; the gain is apportioned per consumed lot into LTCG / STCG.

  Charges (Demat Charge rows of the Part II Reconciliation sheet):
      Dr  <demat-charges expense account>  = charge
      Cr  <broker account>                 = charge
      The expense account is chosen on the form (remembered per entity). With
      no account chosen NOTHING is written and the run is flagged incomplete.

Flags (printed first, repeated in run_info.json for the Review tab):
  * FLAG  New security - a PURCHASE whose security has no account in the book:
          not booked; listed in NewSecurities.csv with a suggested account path.
  * FLAG  matched by name similarity - check (written, but listed with score).
  * RED FLAG  a SALE that cannot be booked cleanly (no account / unreadable
          quantity / more shares than the book holds / inconsistent proceeds):
          never written, never given a partial cost basis.
  * RED FLAG  completeness: opening + bank legs + every broker leg emitted must
          equal the broker ledger's closing balance; the difference is shown.

Output (one CSV per type, multi-split layout — consecutive rows = one txn):
    Date, Transaction ID, Description, Account, Amount, Shares, Currency
GnuCash sign convention: Debit positive, Credit negative; per txn the Amount
column sums to zero. Account = full colon path WITHOUT "Root Account:".
Import each file with the "Multi-split" box ticked, skipping 1 header line; map
Amount->Amount and Shares->Shares (do NOT use a Price column).

Usage:
    python build_krc_gnucash.py <bills_xlsx> <gnucash_path> <out_dir> [config_yaml]
        [--entity KEY] [--demat-account "Expenses:...:Demat Charges"]

Exit codes: 0 ok; 1 bad args/inputs; 2 produced but some rows need review.
"""
from __future__ import annotations
import csv, re, sys
from datetime import date
from fractions import Fraction
from pathlib import Path

# IMP-15: the shared already-in-book rule. This script runs as its own process,
# so it finds the module by path rather than relying on the `agents` package.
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
from agents import _paths  # noqa: E402
_paths.ensure_agents_dir()
import book_check as shared_book_check  # noqa: E402
from gnc_book import GncBookUnreadable, read_book_bytes  # noqa: E402

DEFAULT_CONFIG = "Data/settings/krc_gnucash_config.yaml"


# ---------- config ----------
def load_config(explicit: str | None):
    import yaml
    path = Path(explicit) if explicit else Path(DEFAULT_CONFIG)
    defaults = {
        "long_term_threshold_months": 12,
        "accounts": {
            "broker": "Assets:Current Assets:Brokers:KR Choksey",
            "slbs_income": "Income:Income from SLBS",
            "ltcg": "Income:Long Term Capital Gain",
            "stcg": "Income:Short Term Capital Gain",
        },
        "currency": "INR",
        "security_aliases": {},
    }
    if path.is_file():
        try:
            user = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
            for k, v in user.items():
                if k == "accounts" and isinstance(v, dict):
                    defaults["accounts"].update(v)
                else:
                    defaults[k] = v
        except Exception as e:
            print(f"WARNING: could not read config {path}: {e}; using defaults.",
                  file=sys.stderr)
    else:
        # write a template so the user has something to edit next time
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(yaml.safe_dump(defaults, sort_keys=False), encoding="utf-8")
            print(f"NOTE: wrote a default config template to {path}")
        except Exception:
            pass
    return defaults, str(path)


# ---------- dates ----------
_MONTHS = {m: i for i, m in enumerate(
    ["jan","feb","mar","apr","may","jun","jul","aug","sep","oct","nov","dec"], 1)}

def parse_date(s):
    if not s:
        return None
    s = str(s).strip()
    m = re.match(r"(\d{1,2})/(\d{1,2})/(\d{4})", s)      # DD/MM/YYYY (Bills)
    if m:
        d, mo, y = map(int, m.groups()); return date(y, mo, d)
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", s)           # YYYY-MM-DD (GnuCash)
    if m:
        y, mo, d = map(int, m.groups()); return date(y, mo, d)
    m = re.match(r"([A-Za-z]{3})\s+(\d{1,2})\s+(\d{4})", s)  # "Dec 7 2023" (old CN)
    if m:
        mo = _MONTHS.get(m.group(1).lower()); 
        if mo:
            return date(int(m.group(3)), mo, int(m.group(2)))
    return None

def shift_months_back(d: date, n: int) -> date:
    total = (d.year * 12 + (d.month - 1)) - n
    y, mo = divmod(total, 12)
    mo += 1
    day = min(d.day, [31,29 if y%4==0 and (y%100!=0 or y%400==0) else 28,31,30,31,30,31,31,30,31,30,31][mo-1])
    return date(y, mo, day)


# ---------- gnucash book ----------
# GnuCash "special account types" (KVP slots) are NOT valid posting targets and
# must never be offered as a security-match candidate: a placeholder is a header
# account, a hidden account is a delisted/retired holding. These are the boolean
# 'true' slots; 'opening-balance' is an 'equity-type' string slot.
#
# Self-contained mirror of agents.gnucash_accounts.BOOL_FLAG_KEYS (this script
# runs as a stand-alone subprocess). tests/test_gnucash_accounts.py guards the
# two lists against drift.
SPECIAL_BOOL_FLAG_KEYS = ("placeholder", "hidden", "tax-related",
                          "auto-interest-transfer")
_SPECIAL_TRUE_VALUES = ("true", "t", "1", "yes", "y")


def _is_special(account_xml):
    """True if a <gnc:account> XML block carries any special-type flag slot."""
    for mm in re.finditer(
        r"<slot:key>(.*?)</slot:key>\s*<slot:value[^>]*>(.*?)</slot:value>",
        account_xml, re.S,
    ):
        key = mm.group(1).strip()
        val = mm.group(2).strip().lower()
        if key in SPECIAL_BOOL_FLAG_KEYS and val in _SPECIAL_TRUE_VALUES:
            return True
        if key == "equity-type" and val == "opening-balance":
            return True
    return False


def _is_hidden(account_xml):
    """True if a <gnc:account> XML block carries the 'hidden' flag slot."""
    for mm in re.finditer(
        r"<slot:key>(.*?)</slot:key>\s*<slot:value[^>]*>(.*?)</slot:value>",
        account_xml, re.S,
    ):
        if (mm.group(1).strip() == "hidden"
                and mm.group(2).strip().lower() in _SPECIAL_TRUE_VALUES):
            return True
    return False


def load_book(gnucash_path):
    xml = read_book_bytes(gnucash_path).decode("utf-8", "replace")
    acc = {}
    for a in re.findall(r"<gnc:account[^>]*>.*?</gnc:account>", xml, re.S):
        gid = (re.search(r"<act:id[^>]*>(.*?)</act:id>", a) or [None, ""])[1]
        name = (re.search(r"<act:name>(.*?)</act:name>", a) or [None, ""])[1]
        typ = (re.search(r"<act:type>(.*?)</act:type>", a) or [None, ""])[1]
        par = (re.search(r"<act:parent[^>]*>(.*?)</act:parent>", a) or [None, None])[1]
        acc[gid] = {"name": _unescape(name), "typ": typ, "par": par,
                    "special": _is_special(a), "hidden": _is_hidden(a)}

    def path(g):
        parts = []
        while g and g in acc and acc[g]["typ"] != "ROOT":
            parts.append(acc[g]["name"]); g = acc[g]["par"]
        return ":".join(reversed(parts))

    paths = {g: path(g) for g in acc}
    stock_guids = {g for g, d in acc.items() if d["typ"] in ("STOCK", "MUTUAL")}

    # FIFO holdings: replay all txns in date order; per stock account keep
    # remaining lots [date, shares_remaining(Fraction), price(Fraction)].
    txs = re.findall(r"<gnc:transaction[^>]*>.*?</gnc:transaction>", xml, re.S)
    def txdate(t):
        m = re.search(r"<trn:date-posted>.*?<ts:date>(.*?)</ts:date>", t, re.S)
        return m.group(1)[:10] if m else ""
    lots = {g: [] for g in stock_guids}
    for t in sorted(txs, key=txdate):
        d = txdate(t)
        for sp in re.findall(r"<trn:split>.*?</trn:split>", t, re.S):
            ga = (re.search(r"<split:account[^>]*>(.*?)</split:account>", sp) or [None, ""])[1]
            if ga not in stock_guids:
                continue
            val = _frac((re.search(r"<split:value>(.*?)</split:value>", sp) or [None, "0/1"])[1])
            qty = _frac((re.search(r"<split:quantity>(.*?)</split:quantity>", sp) or [None, "0/1"])[1])
            if qty > 0:
                lots[ga].append([parse_date(d), qty, (val / qty if qty else Fraction(0))])
            elif qty < 0:
                need = -qty
                while need > 0 and lots[ga]:
                    lot = lots[ga][0]
                    take = min(lot[1], need); lot[1] -= take; need -= take
                    if lot[1] == 0:
                        lots[ga].pop(0)
    # holdings keyed by full account path
    holdings = {}
    for g, ls in lots.items():
        rem = [lot for lot in ls if lot[1] > 0]
        if rem:
            holdings[paths[g]] = rem
    return acc, paths, stock_guids, holdings

def _frac(s):
    n, d = s.split("/"); return Fraction(int(n), int(d))

def _unescape(s):
    return (s.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")
             .replace("&apos;", "'").replace("&quot;", '"'))


# ---------- security name matching ----------
_DROP = {"LTD", "LTD.", "LIMITED", "THE", "LI", "L", "AND", "&", "CO", "COMPANY",
         "INDIA", "(INDIA)", "PVT", "PRIVATE"}

def _tokens(name):
    # strip apostrophes/periods WITHIN words first ("Acme's"->"ACMES",
    # "Dr."->"DR") so they don't fragment tokens, then split on other punctuation.
    name = (name or "").upper().replace("'", "").replace("\u2019", "").replace(".", "")
    name = re.sub(r"[^A-Za-z0-9 ]", " ", name)
    return {w for w in name.split() if w and w not in _DROP}

def match_security(bills_name, stock_paths, aliases):
    if bills_name in aliases:
        return aliases[bills_name], "alias"
    bt = _tokens(bills_name)
    if not bt:
        return None, "no-tokens"
    best, score = None, 0.0
    for p in stock_paths:
        leaf = p.split(":")[-1]
        st = _tokens(leaf)
        if not st:
            continue
        shared = len(bt & st)
        j = shared / len(bt | st)
        # KRC-03: ONE shared word ("ALPHA" in "ALPHA STEEL" vs "ALPHA") is never
        # enough to book a purchase to somebody else's stock account; unless the
        # two names are word-for-word equal, at least two words must be shared.
        if shared < 2 and bt != st:
            continue
        if j > score:
            best, score = p, j
    return (best, f"fuzzy:{score:.2f}") if score >= 0.5 else (None, f"fuzzy:{score:.2f}")


# ---------- bills ----------
def load_bills(xlsx):
    import openpyxl
    wb = openpyxl.load_workbook(xlsx, data_only=True)
    ws = wb["Bills"] if "Bills" in wb.sheetnames else wb.active
    rows = list(ws.iter_rows(values_only=True))
    hdr = {h: i for i, h in enumerate(rows[0])}
    def col(r, name):
        i = hdr.get(name)
        return r[i] if i is not None and i < len(r) else None
    bills = []
    for r in rows[1:]:
        if not any(r):
            continue
        bills.append({
            "cn_no": col(r, "CN No"),
            "type": col(r, "Type"),
            "date": col(r, "Date"),
            "settlement": col(r, "Settlement No"),
            "security": col(r, "Security"),
            "quantity": col(r, "Quantity"),
            "net": col(r, "Net/Bill Amount"),
            "direction": col(r, "Direction"),
        })
    return bills


# ---------- entry building ----------
def f2(x):
    return round(float(x), 2)

def suggest_parent(stock_paths):
    """Common parent of the book's existing stock accounts (derived, never
    hard-coded), or None when the book has none / they share no parent."""
    parents = [p.split(":")[:-1] for p in stock_paths if ":" in p]
    if not parents:
        return None
    common = parents[0]
    for pp in parents[1:]:
        n = 0
        while n < min(len(common), len(pp)) and common[n] == pp[n]:
            n += 1
        common = common[:n]
    return ":".join(common) or None


# ---------- IMP-17: already-in-book check ----------
def _cents(x):
    return int(round(float(x) * 100))


def bill_id(b):
    """The Num this run gives a bill's journal (same text build_entries writes)."""
    if b.get("type") == "SLBM":
        return f"KRC-L{b['settlement'] or b['cn_no']}"
    if str(b.get("direction") or "").startswith("Receiv"):
        return f"KRC-S{b['cn_no']}"
    return f"KRC-P{b['cn_no']}"


def load_book_txns(gnucash_path, paths):
    """Every book transaction as {num, date, splits{path: [cents, qty]}} - read
    only for the already-in-book check. Raises on anything it cannot read, so
    the caller can say NOT CHECKED instead of guessing."""
    xml = read_book_bytes(gnucash_path).decode("utf-8", "replace")
    out = []
    for t in re.findall(r"<gnc:transaction[^>]*>.*?</gnc:transaction>", xml, re.S):
        dm = re.search(r"<trn:date-posted>.*?<ts:date>(.*?)</ts:date>", t, re.S)
        d = parse_date(dm.group(1)[:10]) if dm else None
        if d is None:
            raise ValueError("a book transaction has no readable posted date")
        nm = re.search(r"<trn:num>(.*?)</trn:num>", t, re.S)
        splits = {}
        for sp in re.findall(r"<trn:split>.*?</trn:split>", t, re.S):
            ga = (re.search(r"<split:account[^>]*>(.*?)</split:account>", sp) or [None, ""])[1]
            if ga not in paths:
                raise ValueError(f"a book split points at an unknown account ({ga!r})")
            vm = re.search(r"<split:value>(.*?)</split:value>", sp)
            qm = re.search(r"<split:quantity>(.*?)</split:quantity>", sp)
            if not vm:
                raise ValueError("a book split has no value")
            val = _frac(vm.group(1))
            qty = _frac(qm.group(1)) if qm else Fraction(0)
            cur = splits.setdefault(paths[ga], [0, Fraction(0)])
            cur[0] += int(round(float(val) * 100)); cur[1] += qty
        out.append({"num": (_unescape(nm.group(1)).strip() if nm else ""),
                    "date": d, "splits": splits})
    return out


class BookIndex:
    """The book's transactions, each usable for at most ONE bill (IMP-16 rule).
    IMP-15: the Num / same-date rule is the shared book_check module's; this
    class only converts this script's dicts to its types and back."""
    def __init__(self, txns, reserved_nums=()):
        self.txns = txns
        self._bt = [
            shared_book_check.BookTxn(
                id=str(i), num=t["num"], date=t["date"],
                legs=tuple((p, v[0]) for p, v in t["splits"].items()),
                qty=tuple((p, v[1]) for p, v in t["splits"].items()))
            for i, t in enumerate(txns)]
        self._chk = shared_book_check.BookChecker(
            self._bt, reserved_nums, shared_book_check.Options(net_per_account=True))

    @staticmethod
    def _sig(txn):
        return {p: v[0] for p, v in txn["splits"].items() if v[0] != 0}

    def classify(self, num, dt, want, exact=True, stock=None):
        """-> None | ("DEFINITE", txn) | ("MISMATCH", txn) | ("PROBABLE", [txns], tie)
        `want` = {account path: cents}. DEFINITE/MISMATCH consume the book txn."""
        entry = shared_book_check.Entry(
            num=num, date=parse_date(dt), legs=tuple(want.items()), subset=not exact,
            qty=((stock[0], stock[1]),) if stock else ())
        v = self._chk.check(entry)
        if v.kind == shared_book_check.DEFINITE:
            return ("DEFINITE", self.txns[int(v.book.id)])
        if v.kind == shared_book_check.MISMATCH:
            return ("MISMATCH", self.txns[int(v.book.id)])
        if v.kind == shared_book_check.PROBABLE:
            return ("PROBABLE", [self.txns[int(v.book.id)]], False)
        if v.kind == shared_book_check.TIE:
            return ("PROBABLE", [self.txns[int(t.id)] for t in v.candidates], True)
        return None


def _sig_text(sig):
    return ", ".join(f"{p} {c / 100:+.2f}" for p, c in sorted(sig.items())) or "(no amounts)"


def entry_want(entry):
    w = {}
    for acc_, amt, _sh in entry["splits"]:
        w[acc_] = w.get(acc_, 0) + _cents(amt)
    return {p: c for p, c in w.items() if c != 0}


def book_check(book, notes, row, entry_id, dt, want, exact=True, stock=None):
    """Run the check for one journal. Returns True when it must be LEFT OUT.
    Records the outcome on `notes` (in_book / mismatch / possible)."""
    if book is None:
        return False
    res = book.classify(entry_id, dt, want, exact, stock)
    if res is None:
        return False
    info = {"id": entry_id, "cn_no": row.get("cn_no"), "type": row.get("type"),
            "security": row.get("security"), "net": row.get("net"), "date": dt}
    if res[0] == "DEFINITE":
        info["book_date"] = res[1]["date"].isoformat()
        notes["in_book"].append(info)
        return True
    if res[0] == "MISMATCH":
        info.update(book_date=res[1]["date"].isoformat(),
                    book_text=_sig_text(BookIndex._sig(res[1])),
                    run_text=_sig_text(want))
        notes["mismatch"].append(info)
        return True
    info.update(book_dates=[t["date"].isoformat() for t in res[1]], tie=res[2],
                book_text="; ".join(_sig_text(BookIndex._sig(t)) for t in res[1]))
    notes["possible"].append(info)
    return False


def build_entries(bills, cfg, paths, holdings, notes=None, book=None):
    """`notes` (optional dict) collects KRC-03 flags: notes["new_securities"]
    (purchases with no account) and notes["fuzzy"] (name-similarity matches)."""
    if notes is None:
        notes = {}
    notes.setdefault("new_securities", [])
    notes.setdefault("fuzzy", [])
    for _k in ("in_book", "mismatch", "possible", "left_out_entries"):
        notes.setdefault(_k, [])
    acct = cfg["accounts"]
    stock_paths = [p for g, p in paths.items()]  # all paths; matcher filters by leaf tokens
    # restrict to STOCK/MUTUAL leaves for matching
    stock_only = [p for p in holdings.keys()] or stock_paths
    # better: pass actual stock account paths
    purchases, sales, slbm, review = [], [], [], []
    thr = int(cfg.get("long_term_threshold_months", 12))

    # process chronologically so an in-run purchase feeds a later sale's FIFO
    def bkey(b):
        d = parse_date(b["date"]); return d or date.min
    for b in sorted(bills, key=bkey):
        net = b["net"]
        if net is None:
            review.append((b, "no net amount")); continue
        net = f2(net)
        dt = b["date"]
        row = {"cn_no": b["cn_no"], "type": b["type"], "security": b["security"], "net": net}
        if b["type"] == "SLBM":
            ent = {
                "id": f"KRC-L{b['settlement'] or b['cn_no']}",
                "date": dt, "desc": f"SLBM {b['security']} (CN {b['cn_no']}, settle {b['settlement']})",
                "splits": [
                    (acct["broker"], net, None),
                    (acct["slbs_income"], -net, None),
                ],
            }
            if book_check(book, notes, row, ent["id"], dt, entry_want(ent)):
                notes["left_out_entries"].append(ent)
            else:
                slbm.append(ent)
            continue
        # TRADE -> Purchase or Sale by direction
        sec_path, how = match_security(b["security"], _stock_paths, cfg.get("security_aliases") or {})
        qty = b["quantity"]
        is_sale = str(b["direction"] or "").startswith("Receiv")
        if sec_path is None:
            review.append((b, f"no security account match ({how}) for {b['security']!r}"))
            if not is_sale:
                parent = suggest_parent(_stock_paths)
                name = str(b["security"] or "").strip()
                notes["new_securities"].append({
                    "security": name, "cn_no": b["cn_no"], "date": dt,
                    "suggested_account": (f"{parent}:{name}" if parent else
                                          "(no existing stock accounts to take a parent from - choose one)"),
                })
            continue
        if how.startswith("fuzzy:") and not how.endswith(":1.00"):
            notes["fuzzy"].append({"bill_name": b["security"], "account": sec_path,
                                   "score": how.split(":", 1)[1], "cn_no": b["cn_no"]})
        if not is_sale:
            # Purchase
            ent = {
                "id": f"KRC-P{b['cn_no']}",
                "date": dt, "desc": f"Buy {b['security']} (CN {b['cn_no']})",
                "splits": [
                    (sec_path, net, qty),
                    (acct["broker"], -net, None),
                ],
            }
            q = Fraction(str(qty)) if qty else Fraction(0)
            # IMP-17: a purchase already in the book is left out AND adds no lot -
            # load_book already replayed its lot from the book, so adding it again
            # would count the same shares twice.
            if book_check(book, notes, row, ent["id"], dt, entry_want(ent),
                          stock=(sec_path, q) if q > 0 else None):
                notes["left_out_entries"].append(ent)
                continue
            purchases.append(ent)
            # add lot to holdings for later sales in this run
            if q > 0:
                holdings.setdefault(sec_path, []).append([parse_date(dt), q, Fraction(str(net)) / q])
        else:
            # Sale — FIFO cost basis + LTCG/STCG split
            q = abs(Fraction(str(qty))) if qty else Fraction(0)
            if q == 0:
                review.append((b, f"sale quantity could not be read from the contract "
                                  f"note for {b['security']} (CN {b['cn_no']}) — cannot "
                                  f"book a FIFO sale; re-run Reconcile or fix the "
                                  f"Quantity in the Bills workbook")); continue
            if net <= 0:
                review.append((b, f"sale proceeds inconsistent with the bill: net "
                                  f"amount {net:.2f} for {float(q)} shares of "
                                  f"{b['security']} (CN {b['cn_no']}) is not a "
                                  f"positive sale proceed")); continue
            # IMP-17: a sale already in the book has ALREADY consumed its lots in
            # load_book's replay; selling it again would eat the next lots, so
            # it is checked (and left out) BEFORE any FIFO work. Only the
            # deterministic legs are compared (proceeds + the stock account's
            # share count): cost and gain legs depend on the lots.
            if book_check(book, notes, row, f"KRC-S{b['cn_no']}", dt,
                          {acct["broker"]: _cents(net)}, exact=False, stock=(sec_path, -q)):
                notes["left_out_entries"].append({"id": f"KRC-S{b['cn_no']}", "date": dt,
                                                  "splits": [(acct["broker"], net, None)]})
                continue
            lots = holdings.get(sec_path, [])
            avail = sum(lot[1] for lot in lots)
            if avail < q:
                review.append((b, f"insufficient FIFO lots for sale of {b['security']} "
                                  f"(need {float(q)}, have {float(avail)})")); continue
            sale_dt = parse_date(dt)
            cutoff = shift_months_back(sale_dt, thr) if sale_dt else None
            proceeds_per_share = Fraction(str(net)) / q
            need = q; cost = Fraction(0); lt = Fraction(0); st = Fraction(0)
            while need > 0 and lots:
                lot = lots[0]
                take = min(lot[1], need)
                lot_cost = take * lot[2]
                lot_proceeds = take * proceeds_per_share
                gain = lot_proceeds - lot_cost
                cost += lot_cost
                if cutoff and lot[0] and lot[0] < cutoff:
                    lt += gain
                else:
                    st += gain
                lot[1] -= take; need -= take
                if lot[1] == 0:
                    lots.pop(0)
            splits = [
                (acct["broker"], net, None),                 # Dr proceeds
                (sec_path, -f2(cost), -abs(float(qty))),     # Cr cost basis, -shares
            ]
            if round(float(lt), 2) != 0:
                splits.append((acct["ltcg"], -f2(lt), None))
            if round(float(st), 2) != 0:
                splits.append((acct["stcg"], -f2(st), None))
            # rounding guard: force exact zero-sum onto the last gain split
            drift = round(sum(s[1] for s in splits), 2)
            if drift and len(splits) > 2:
                a, amt, sh = splits[-1]
                splits[-1] = (a, round(amt - drift, 2), sh)
            sales.append({
                "id": f"KRC-S{b['cn_no']}",
                "date": dt,
                "desc": f"Sell {b['security']} (CN {b['cn_no']})",
                "splits": splits,
            })
    return purchases, slbm, sales, review


# ---------- Part II Reconciliation sheet (ledger rows) ----------
def _to_float(v):
    if v is None or v == "":
        return None
    try:
        return float(str(v).replace(",", ""))
    except ValueError:
        return None


def load_ledger_rows(xlsx):
    """Rows of the Part II 'Reconciliation' sheet, or None when the workbook has
    no such sheet (an older / hand-made Bills workbook)."""
    import openpyxl
    wb = openpyxl.load_workbook(xlsx, data_only=True)
    if "Reconciliation" not in wb.sheetnames:
        return None
    rows = list(wb["Reconciliation"].iter_rows(values_only=True))
    head_i = next((i for i, r in enumerate(rows)
                   if r and r[0] == "Date" and "Category" in r), None)
    if head_i is None:
        return None
    hdr = {h: i for i, h in enumerate(rows[head_i]) if h}

    def col(r, name):
        i = hdr.get(name)
        return r[i] if i is not None and i < len(r) else None
    out = []
    for r in rows[head_i + 1:]:
        if not any(r):
            continue
        out.append({
            "date": col(r, "Date"), "particulars": col(r, "Particulars") or "",
            "debit": _to_float(col(r, "Debit")), "credit": _to_float(col(r, "Credit")),
            "balance": _to_float(col(r, "Balance")), "drcr": col(r, "Dr/Cr"),
            "category": col(r, "Category"),
        })
    return out


def read_client_code(xlsx):
    """Client / trading code the Part II run recorded (Run Info sheet), or None.
    Never inferred."""
    import openpyxl
    wb = openpyxl.load_workbook(xlsx, data_only=True)
    if "Run Info" not in wb.sheetnames:
        return None
    for r in wb["Run Info"].iter_rows(values_only=True):
        if r and r[0] == "Client Code" and len(r) > 1 and r[1]:
            return str(r[1])
    return None


# ---------- demat-charge expense account ----------
def valid_expense_paths(acc, paths):
    """EXPENSE accounts that are valid posting targets: not placeholder /
    hidden / otherwise special, and not under a hidden parent."""
    def under_hidden(g):
        cur, seen = acc[g]["par"], set()
        while cur and cur in acc and cur not in seen:
            seen.add(cur)
            if acc[cur].get("hidden"):
                return True
            cur = acc[cur]["par"]
        return False
    return {paths[g] for g, d in acc.items()
            if d["typ"] == "EXPENSE" and not d["special"] and not under_hidden(g)}


def resolve_demat_account(cfg, entity, explicit, valid):
    """-> (account path or None, source, message). Never guesses: an account
    that is not a valid expense account in THIS book is not used."""
    explicit = (explicit or "").strip()
    if explicit:
        if explicit in valid:
            return explicit, "form", ""
        return None, "", (f"The demat-charges account {explicit!r} is not a usable "
                          f"expense account in this book (missing, hidden or a header "
                          f"account), so it was not used.")
    remembered = ((cfg.get("demat_expense_accounts") or {}).get(entity)
                  if entity else None)
    if remembered:
        if remembered in valid:
            return remembered, "remembered", ""
        return None, "", (f"The remembered demat-charges account {remembered!r} for this "
                          f"entity is not a usable expense account in this book, so it "
                          f"was not used.")
    return None, "", ""


def remember_demat_account(cfg_path, entity, account):
    """Persist entity -> account in the config (other keys kept)."""
    import yaml
    p = Path(cfg_path)
    try:
        cur = yaml.safe_load(p.read_text(encoding="utf-8")) if p.is_file() else {}
        cur = cur if isinstance(cur, dict) else {}
        m = dict(cur.get("demat_expense_accounts") or {})
        m[entity] = account
        cur["demat_expense_accounts"] = m
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(yaml.safe_dump(cur, sort_keys=False), encoding="utf-8")
        return True
    except Exception as e:
        print(f"WARNING: could not remember the demat account in {p}: {e}", file=sys.stderr)
        return False


def demat_rows(ledger_rows):
    """Ledger rows the Part II reconciliation categorised 'Demat Charge' -
    never a bank pay-in/pay-out, a bill or an opening balance."""
    return [r for r in (ledger_rows or []) if r["category"] == "Demat Charge"
            and round((r["debit"] or 0.0) - (r["credit"] or 0.0), 2) != 0]


def charge_nums(dem):
    """IMP-20: a stable Num per demat charge, derived from the charge's OWN data
    (KRC-D<yyyymmdd>-<amount in paise>; a credit/refund gets an R before the
    paise), never from its position in the ledger. Adding or removing an
    unrelated ledger row therefore never renames a charge, so the IMP-17
    same-Num-other-amount check cannot fire falsely.

    Charges sharing date and amount are told apart by occurrence: the first
    carries no suffix, the next ones -2, -3 ... Occurrence order is by the
    charge's particulars text, then by ledger order. Two charges identical in
    date, amount AND particulars are indistinguishable, so they are numbered by
    occurrence among the identical ones (ledger order has no other meaning
    for them). Returns the Nums in the same order as `dem`."""
    keyed = []
    for i, r in enumerate(dem):
        amt = round((r["debit"] or 0.0) - (r["credit"] or 0.0), 2)
        d = parse_date(r["date"])
        day = d.strftime("%Y%m%d") if d else re.sub(r"\W", "", str(r["date"]))
        paise = int(round(abs(amt) * 100))
        base = f"KRC-D{day}-{'R' if amt < 0 else ''}{paise}"
        keyed.append((base, str(r["particulars"]).strip(), i))
    nums = [None] * len(dem)
    seen = {}
    for base, part, i in sorted(keyed):
        seen[base] = seen.get(base, 0) + 1
        nums[i] = base if seen[base] == 1 else f"{base}-{seen[base]}"
    return nums


def build_charges(ledger_rows, broker, expense):
    """One transaction per Demat Charge row: Dr expense / Cr broker."""
    out = []
    dem = demat_rows(ledger_rows)
    for num, r in zip(charge_nums(dem), dem):
        amt = round((r["debit"] or 0.0) - (r["credit"] or 0.0), 2)
        out.append({
            "id": num, "date": r["date"],
            "desc": f"Demat charge: {str(r['particulars']).strip()[:80]}",
            "splits": [(expense, amt, None), (broker, -amt, None)],
        })
    return out


def completeness(ledger_rows, emitted_entries, broker):
    """Opening + bank legs + every emitted broker leg vs the ledger closing.
    Asset view of the broker account (a ledger credit = Dr broker).
    -> (difference, expected_closing, ledger_closing), or None if the ledger
    has no closing balance."""
    base = 0.0
    for r in ledger_rows:
        if r["category"] in ("Opening Balance", "Bank Pay-In", "Bank Pay-Out"):
            base += (r["credit"] or 0.0) - (r["debit"] or 0.0)
    moved = sum(a for e in emitted_entries for (acc_, a, _s) in e["splits"] if acc_ == broker)
    closing = None
    for r in reversed(ledger_rows):
        if r["balance"] is not None and r["drcr"]:
            closing = r["balance"] * (1 if str(r["drcr"]).strip().lower().startswith("c") else -1)
            break
    if closing is None:
        return None
    expected = round(base + moved, 2)
    return round(expected - closing, 2), expected, round(closing, 2)


# ---------- flags ----------
_SALE_REASON_PREFIXES = ("no security account match", "sale quantity could not be read",
                         "insufficient FIFO lots", "sale proceeds inconsistent",
                         "no net amount")


def _is_sale_bill(b):
    return b.get("type") != "SLBM" and str(b.get("direction") or "").startswith("Receiv")


def sale_red_flags(review):
    """RED FLAG lines for every SALE that could not be booked (KRC-03 b)."""
    out = []
    for b, why in review:
        if _is_sale_bill(b) and why.startswith(_SALE_REASON_PREFIXES):
            out.append(f"RED FLAG - Sale NOT booked: {b['security']}, CN {b['cn_no']}, "
                       f"{_isod(b['date'])}: {why}. Nothing was written for it.")
    return out


def new_security_flags(new_securities):
    out = []
    for n in new_securities:
        out.append(
            f"FLAG - New security - create it in GnuCash first: {n['security']} "
            f"(CN {n['cn_no']}). Suggested account: {n['suggested_account']} | type: Stock | "
            f"commodity: create in Security Editor (namespace and symbol: your choice). "
            f"Not booked; create the commodity and account, then re-run.")
    return out


def fuzzy_flags(fuzzy):
    return [f"FLAG - matched by name similarity - check: {f['bill_name']!r} -> "
            f"{f['account']} (score {f['score']}, CN {f['cn_no']})" for f in fuzzy]


def _id_line(i):
    return f"{i['id']} ({i['security']}, {i['date']})"


def book_red_flags(notes, not_checked):
    out = []
    if not_checked:
        out.append("RED FLAG - NOT CHECKED: the book's transactions could not be read, so "
                   "contract notes already in the book were NOT looked for. Importing these "
                   f"files may double-book. Reason: {not_checked}")
    for i in notes["mismatch"]:
        out.append(f"RED FLAG - IN BOOK, DIFFERENT AMOUNTS: {_id_line(i)} is already in the "
                   f"book under that Num (dated {i['book_date']}) but with other amounts. "
                   f"Book: {i['book_text']}. This run: {i['run_text']}. LEFT OUT of the "
                   f"import files; decide which is right.")
    return out


def possible_flags(notes):
    out = []
    for i in notes["possible"]:
        tie = (" More than one book transaction fits - none was picked: " if i["tie"]
               else " Book transaction: ")
        out.append(f"FLAG - Possibly already in the book - check before importing: "
                   f"{_id_line(i)} matches a book transaction with the same date, amounts "
                   f"and accounts but a different Num.{tie}{i['book_text']}. It stays in "
                   f"the import files.")
    return out


def book_review_rows(notes):
    rows = []
    for i in notes["mismatch"]:
        rows.append((i, f"IN BOOK, DIFFERENT AMOUNTS (left out): {i['id']}; book "
                        f"{i['book_text']}; this run {i['run_text']}"))
    for i in notes["possible"]:
        rows.append((i, f"Possibly already in the book - check before importing: {i['id']} "
                        f"resembles a book transaction ({i['book_text']})"))
    for i in notes["in_book"]:
        rows.append((i, f"Already in the book (left out): {i['id']} matches the book "
                        f"transaction dated {i['book_date']}"))
    return rows


def write_new_securities(path, new_securities):
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = safe_cells.writer(f)
        w.writerow(["Security (as on bill)", "CN No", "Date", "Suggested account path",
                    "Account type", "Commodity"])
        for n in new_securities:
            w.writerow([n["security"], n["cn_no"], _isod(n["date"]), n["suggested_account"],
                        "Stock", "create in Security Editor (namespace and symbol: your choice)"])


# ---------- csv ----------
def _isod(val):
    d = parse_date(val)
    return d.isoformat() if d else str(val)


def write_csv(entries, out_path, currency):
    # Stock entries (Purchase/Sale) carry share quantities and need the
    # Value/Amount/Price columns. SLBM is currency-only (no security account)
    # and uses the simple signed Amount column (same shape as the 26AS journal).
    has_stock = any(sh not in (None, "") for e in entries for (_a, _m, sh) in e["splits"])
    with open(out_path, "w", newline="", encoding="utf-8") as f:
        w = safe_cells.writer(f)
        if has_stock:
            # Value = money (INR, sums to zero). Amount = account-commodity
            # units (SHARES for stock rows, INR for cash rows) -> exact share
            # count, no division. Price (per-share) is a FALLBACK: map EITHER
            # Value+Amount (recommended) OR Value+Price, not all three.
            w.writerow(["Date", "Transaction ID", "Number", "Description",
                        "Account", "Value", "Amount", "Price", "Currency"])
            for e in entries:
                dstr = _isod(e["date"])
                for acc, amt, sh in e["splits"]:
                    if sh not in (None, ""):                 # stock row
                        units = _shares(sh)
                        shf = abs(float(sh))
                        price = f"{abs(amt) / shf:.6f}" if shf else ""
                    else:                                    # cash/income/gain row
                        units, price = f"{amt:.2f}", ""
                    w.writerow([dstr, e["id"], e["id"], e["desc"], acc,
                                f"{amt:.2f}", units, price, currency])
        else:
            # SLBM: currency-only -> simple signed Amount (Dr +, Cr -, sums to 0).
            w.writerow(["Date", "Transaction ID", "Number", "Description",
                        "Account", "Amount", "Currency"])
            for e in entries:
                dstr = _isod(e["date"])
                for acc, amt, sh in e["splits"]:
                    w.writerow([dstr, e["id"], e["id"], e["desc"], acc,
                                f"{amt:.2f}", currency])


def _shares(sh):
    v = float(sh)
    return f"{v:.4f}".rstrip("0").rstrip(".") if v != int(v) else str(int(v))


# ---------- KRC-06: the accounts this run posts to must be usable ----------
_ACCOUNT_ORDER = ("broker", "slbs_income", "ltcg", "stcg")


def accounts_used(cfg, bills, dem, sales):
    """The settings keys (of `accounts:`) this run would post to. An account the
    run does not use is never checked: many books have no SLBS income account."""
    acct = cfg["accounts"]
    used = []
    if bills or dem:
        used.append("broker")
    if any(b.get("type") == "SLBM" for b in bills):
        used.append("slbs_income")
    for key in ("ltcg", "stcg"):
        if any(sp[0] == acct.get(key) for e in sales for sp in e["splits"][2:]):
            used.append(key)
    return used


def unusable_accounts(cfg, used, paths, gnucash_path):
    """[(key, setting, why)] for every used account that cannot receive a posting:
    the setting's exact text must be an account path of the book AND the shared
    TargetGuard must not block it. The root account's path is "" and must never
    be matched by an empty setting."""
    from agents.gnucash_accounts import TargetGuard, load_accounts
    guard = TargetGuard(load_accounts(gnucash_path))
    in_book = {p for p in paths.values() if p}
    bad = []
    for key in used:
        val = cfg["accounts"].get(key)
        if not isinstance(val, str) or val not in in_book:
            bad.append((key, val, "not in this book."))
            continue
        why = guard.blocked_target_reason(val)
        if why:
            m = re.search(r"parent '(.*)' is hidden", why)
            if m:
                text = f"under a hidden parent ({m.group(1)})."
            elif "placeholder" in why:
                text = "a placeholder account in the book."
            else:
                text = "hidden in the book."
            bad.append((key, val, text))
    return bad


def accounts_stop_message(bad, cfg_path):
    n = len(bad)
    head = (f"RED FLAG - Nothing was written: this run posts to {n} account"
            f"{'s' if n != 1 else ''} that cannot be used.")
    lines = [head]
    for key, val, why in bad:
        shown = val if isinstance(val, str) else repr(val)
        lines.append(f'  {key} = "{shown}": {why}')
    lines.append(f'Correct {"them" if n != 1 else "it"} under "accounts:" in '
                 f'{Path(cfg_path).resolve()}, or change the account in GnuCash, '
                 f'save and close the book, then run again.')
    return "\n".join(lines)


# ---------- main ----------
def _parse_args(argv):
    pos, opts, i = [], {}, 0
    while i < len(argv):
        a = argv[i]
        if a in ("--entity", "--demat-account") and i + 1 < len(argv):
            opts[a[2:]] = argv[i + 1]
            i += 2
        else:
            pos.append(a)
            i += 1
    return pos, opts


def main():
    import json
    pos, opts = _parse_args(sys.argv[1:])
    if len(pos) < 3:
        print("Usage: build_krc_gnucash.py <bills_xlsx> <gnucash_path> <out_dir> [config_yaml] "
              "[--entity KEY] [--demat-account PATH]", file=sys.stderr)
        return 1
    bills_xlsx, gnucash_path, out_dir = pos[:3]
    config_yaml = pos[3] if len(pos) > 3 else None
    entity = (opts.get("entity") or "").strip()
    for pth, label in [(bills_xlsx, "Bills xlsx"), (gnucash_path, "GnuCash file")]:
        if not Path(pth).is_file():
            print(f"ERROR: {label} not found: {pth}", file=sys.stderr); return 1
    out = Path(out_dir); out.mkdir(parents=True, exist_ok=True)

    cfg, cfg_path = load_config(config_yaml)
    try:
        acc, paths, stock_guids, holdings = load_book(gnucash_path)
    except GncBookUnreadable as exc:
        print(f"ERROR: {exc}. Nothing was written.", file=sys.stderr)
        return 1
    global _stock_paths
    # Match candidates exclude placeholder/hidden STOCK/MUTUAL accounts (not
    # valid post targets). FIFO holdings (stock_guids) are left whole so a
    # since-hidden holding's prior lots still feed cost-basis calculations.
    _stock_paths = [paths[g] for g in stock_guids if not acc[g]["special"]]
    bills = load_bills(bills_xlsx)

    ledger = load_ledger_rows(bills_xlsx)
    dem = demat_rows(ledger)

    # ---- IMP-17: read the book's own transactions for the already-in-book check
    reserved = {bill_id(b) for b in bills} | set(charge_nums(dem))
    book, not_checked = None, None
    try:
        book = BookIndex(load_book_txns(gnucash_path, paths), reserved)
    except Exception as e:  # noqa: BLE001
        not_checked = str(e) or type(e).__name__

    notes = {}
    purchases, slbm, sales, review = build_entries(bills, cfg, paths, holdings, notes, book)

    # ---- KRC-06: stop before writing anything (the demat step below can write the
    # settings file) when an account this run posts to cannot be used ----
    try:
        bad = unusable_accounts(cfg, accounts_used(cfg, bills, dem, sales), paths, gnucash_path)
    except Exception as exc:   # the book was readable a moment ago
        print(f"ERROR: could not check the accounts: {exc}. Nothing was written.", file=sys.stderr)
        return 1
    if bad:
        print(accounts_stop_message(bad, cfg_path), file=sys.stderr)
        return 1

    # ---- demat charges (KRC-01) ----
    demat_acct, demat_src, demat_msg = resolve_demat_account(
        cfg, entity, opts.get("demat-account"), valid_expense_paths(acc, paths))
    if demat_src == "form" and entity:
        remember_demat_account(cfg_path, entity, demat_acct)
    charges = build_charges(ledger, cfg["accounts"]["broker"], demat_acct) if (dem and demat_acct) else []
    kept_charges = []
    for e in charges:
        row = {"cn_no": e["id"], "type": "DEMAT", "security": e["desc"],
               "net": round(-e["splits"][1][1], 2)}
        if book_check(book, notes, row, e["id"], e["date"], entry_want(e)):
            notes["left_out_entries"].append(e)
        else:
            kept_charges.append(e)
    charges = kept_charges

    red_flags = book_red_flags(notes, not_checked) + sale_red_flags(review)
    flags = (possible_flags(notes) + new_security_flags(notes["new_securities"])
             + fuzzy_flags(notes["fuzzy"]))
    if dem and not demat_acct:
        total = round(sum((r["debit"] or 0.0) - (r["credit"] or 0.0) for r in dem), 2)
        red_flags.append(
            f"RED FLAG - Demat charges NOT booked: {len(dem)} row(s) totalling {total:.2f}. "
            f"No demat-charges expense account is chosen, so Charges.csv was not written and "
            f"the run is incomplete: the broker account will not close to zero until an "
            f"account is picked on the form (then re-run). {demat_msg}".strip())
    elif demat_msg:
        flags.append("FLAG - " + demat_msg)

    # ---- completeness (KRC-01 c) ----
    # entries left out because the book already has them still count: the
    # ledger describes every one of them, so the broker account must add up.
    emitted = purchases + slbm + sales + charges + notes["left_out_entries"]
    comp_line = None
    closing_info = None   # KRC-04: information only, every run
    if ledger is None:
        comp_line = ("Completeness check skipped: the Bills workbook has no Reconciliation "
                     "sheet (re-run Part II Reconcile to get one).")
    else:
        comp = completeness(ledger, emitted, cfg["accounts"]["broker"])
        if comp is None:
            comp_line = "Completeness check skipped: the ledger rows carry no closing balance."
        else:
            diff, expected, closing = comp
            closing_info = (f"INFO: broker account closing balance per the ledger: {closing:.2f} "
                            f"(this run's total: {expected:.2f}). Information only; "
                            f"nothing is booked from it.")
            if abs(diff) >= 0.01:
                red_flags.append(
                    f"RED FLAG - Broker account will NOT close to the ledger: opening + bank "
                    f"legs + every entry written = {expected:.2f}, broker ledger closing = "
                    f"{closing:.2f}, difference {diff:+.2f}. Something is missing or "
                    f"unbooked (see the flags above and Review.csv).")
            else:
                comp_line = (f"Completeness: broker account closes to the ledger "
                             f"({closing:.2f}); difference 0.00.")

    cur = cfg.get("currency", "INR")
    # Only write files that actually contain entries (no empty 0-txn CSVs).
    written = []
    for _name, _entries in [("Purchase", purchases), ("SLBM", slbm), ("Sale", sales),
                            ("Charges", charges)]:
        if _entries:
            write_csv(_entries, out / f"{_name}.csv", cur)
            written.append(f"{_name}.csv")
    if notes["new_securities"]:
        write_new_securities(out / "NewSecurities.csv", notes["new_securities"])
        written.append("NewSecurities.csv")
    book_rows = book_review_rows(notes)
    if review or book_rows:
        with open(out / "Review.csv", "w", newline="", encoding="utf-8") as f:
            w = safe_cells.writer(f); w.writerow(["CN No", "Type", "Security", "Net", "Reason"])
            for b, why in review:
                w.writerow([b["cn_no"], b["type"], b["security"], b["net"], why])
            for r, why in book_rows:
                w.writerow([r["cn_no"], r["type"], r["security"], r["net"], why])
        written.append("Review.csv")

    # Run metadata for the Review tab (UI-27): the run's own client code (as
    # recorded by Part II, else None -> "code not recorded"), plus every flag.
    try:
        (out / "run_info.json").write_text(json.dumps({
            "client_code": read_client_code(bills_xlsx),
            "entity": entity or None,
            "bills_workbook": Path(bills_xlsx).name,
            "red_flags": red_flags,
            "flags": flags,
            "new_securities": [{**n, "date": _isod(n["date"])} for n in notes["new_securities"]],
            "fuzzy_matches": notes["fuzzy"],
            "already_in_book": notes["in_book"],
            "in_book_different_amounts": notes["mismatch"],
            "possibly_in_book": notes["possible"],
            "book_check": "NOT CHECKED" if not_checked else "checked",
            "files": written,
        }, indent=2), encoding="utf-8")
    except Exception as e:  # noqa: BLE001
        print(f"WARNING: could not write run_info.json: {e}", file=sys.stderr)

    # verification: every transaction's Amount column sums to zero
    bad = []
    for label, entries in [("Purchase", purchases), ("SLBM", slbm), ("Sale", sales),
                           ("Charges", charges)]:
        for e in entries:
            tot = round(sum(s[1] for s in e["splits"]), 2)
            if abs(tot) >= 0.01:
                bad.append(f"{label} {e['id']} sums to {tot}")

    # Flags first: they are what the user must act on.
    for line in red_flags + flags:
        print(line)
    if red_flags or flags:
        print("")
    print(f"Config: {cfg_path} (long-term threshold {cfg['long_term_threshold_months']} months)")
    print(f"Bills read: {len(bills)}")
    if notes["in_book"]:
        print(f"Already in the book (left out): {len(notes['in_book'])}")
        for i in notes["in_book"]:
            print(f"  IN BOOK: {i['id']} ({i['security']}, {i['date']}) - same Num and "
                  f"amounts as the book transaction dated {i['book_date']}; not in the CSVs.")
    def _ln(name, entries):
        return (f"{name} entries: {len(entries)} -> {name}.csv" if entries
                else f"{name} entries: 0 (no file written)")
    print(_ln("Purchase", purchases))
    print(_ln("SLBM", slbm))
    print(_ln("Sale", sales))
    print(_ln("Charges", charges))
    if demat_acct:
        print(f"Demat-charges account: {demat_acct} ({demat_src})")
    if comp_line:
        print(comp_line)
    if closing_info:
        print(closing_info)
    print(f"Files written: {', '.join(written) if written else '(none)'}")
    print(f"Needs review:     {len(review)}" + (" -> Review.csv" if (review or book_rows) else ""))
    for b, why in review:
        print(f"  REVIEW: CN {b['cn_no']} ({b['type']}) {b['security']}: {why}")
    if bad:
        print("BALANCE ERRORS:")
        for m in bad:
            print("  " + m)
    else:
        print("All transactions balance (Amount splits sum to zero).")
    return 0 if (not review and not bad and not red_flags and not notes["possible"]) else 2


if __name__ == "__main__":
    raise SystemExit(main())
