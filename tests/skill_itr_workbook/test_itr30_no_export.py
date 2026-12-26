"""
ITR-30: the Advance Tax screen needs no balance-sheet export.

Synthetic data only: made-up PANs, names and amounts. Every book is a synthetic fixture or is built
here; the Accounts folders are built in tmp_path. Nothing under the live Data folder is read.

The balance-sheet export used in the equivalence tests is NOT a real GnuCash export: it is written
here, from the synthetic book, by code that shares nothing with book_tree.py (own sums, own signs, the
fixture_gen row helpers). So those tests prove the code path (same tree, same mapping, same results in
all three handlers), not that a real export matches; real exports were checked by hand on live data.

Negatives (each is written to fail on the code before ITR-30):
  - a return for another PAN or another year is never taken from Accounts, whatever it is named,
  - a correct return with an odd file name is used,
  - a sibling entity's folder is never read, and a folder name with .. or a separator is refused,
  - two passing returns fill nothing and list both,
  - no root, missing folder, broken JSON, an oversized file, too deep: fall back to the book, no crash,
  - nothing in Accounts or the book changes,
  - no HTML file box and no text asking for an export remains on the tab,
  - an advance-tax account that nets to zero still has its dated lines filled,
  - a posting dated after today is not counted; a future year fills nothing.
"""
from __future__ import annotations

import hashlib
import json
import shutil
from datetime import date
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent.parent
FIXTURES = Path(__file__).resolve().parent / "fixtures"

import advance_tax as adv  # noqa: E402
import advance_tax_last_year as ly_mod  # noqa: E402
import book_tree  # noqa: E402
import configs  # noqa: E402
import fixture_gen as fg  # noqa: E402
import mapping as mapping_engine  # noqa: E402
import parse_eguile as pe  # noqa: E402
import parse_gnucash as pg  # noqa: E402
import rules as rules_engine  # noqa: E402
import schedules as sch  # noqa: E402
from test_itr28_last_year_baseline import _itr3  # noqa: E402
from test_itr28_last_year_baseline import _write as _write_json  # noqa: E402
from ui.tabs import _accounts_return as acc_mod  # noqa: E402
from ui.tabs import advance_tax as ui_mod  # noqa: E402

PAN = "AAAPA1111A"
OTHER_PAN = "BBBPB2222B"
FY = "2025-26"
PRIOR = "2024-25"
RULES_DIR = ROOT / "bundling" / "canonical" / "itr" / "rules"


# ---------------------------------------------------------------------------
# An export written from the book, independently of book_tree.py
# ---------------------------------------------------------------------------

_FLIP = {"INCOME", "EXPENSE", "LIABILITY", "EQUITY", "CREDIT", "PAYABLE"}


def export_html(book: pg.Book, asof: date) -> str:
    raw: dict[str, float] = {}
    qty: dict[str, float] = {}
    for t in book.transactions:
        if t.date_posted <= asof:
            for s in t.splits:
                raw[s.account_guid] = raw.get(s.account_guid, 0.0) + float(s.value)
                qty[s.account_guid] = qty.get(s.account_guid, 0.0) + float(s.quantity)
    kids: dict = {}
    for a in book.accounts.values():
        kids.setdefault(a.parent_guid, []).append(a)

    def render(a, depth, re_root):
        own = -raw.get(a.guid, 0.0) if a.type in _FLIP else raw.get(a.guid, 0.0)
        subs = [r for r in (render(k, depth + 1, False) for k in kids.get(a.guid, [])) if r]
        span = max(1, 4 - depth)
        if not subs:
            if abs(own) < 0.005:
                return None
            if a.type in ("STOCK", "MUTUAL"):
                q = f"{qty[a.guid]:,.0f}."
                return [fg._security_row(depth, a.guid, a.name, q, a.commodity_id, own, span)], own
            return [fg._account_row(depth, a.guid, a.name, own, span, negative_class=own < 0)], own
        assert abs(own) < 0.005, "a branch with its own balance cannot be written in an export"
        total = sum(t for _rows, t in subs)
        rows = [fg._account_row(depth, a.guid, a.name, None, span)]
        for r, _t in subs:
            rows += r
        if depth > 0 or re_root:
            rows.append(fg._total_row(depth, a.guid, a.name, total, span,
                                      negative_class=total < 0, section_style=re_root))
        return rows, total

    sections = {"Assets": [], "Liability": [], "Trading": [], "Equity": [], "RE": []}
    for root in [a for a in book.accounts.values() if a.type == "ROOT" and a.name != "Template Root"]:
        for a in kids.get(root.guid, []):
            key = ("RE" if a.type in ("INCOME", "EXPENSE") else
                   {"EQUITY": "Equity", "TRADING": "Trading", "LIABILITY": "Liability",
                    "CREDIT": "Liability", "PAYABLE": "Liability"}.get(a.type, "Assets"))
            r = render(a, 0, key == "RE")
            if r:
                sections[key].append(r)
    body, totals = [], {}
    for key, label in (("Assets", "Assets Accounts"), ("Liability", "Liability Accounts"),
                       ("Trading", "Trading Accounts"), ("Equity", "Equity Accounts")):
        body.append(fg._section_header(label))
        for rows, _t in sections[key]:
            body += rows
        totals[key] = sum(t for _r, t in sections[key])
        body.append(fg._section_total(f"Total {label}", totals[key]))
        body.append(fg._spacer())
    etl = totals["Liability"] + totals["Trading"] + totals["Equity"]
    body.append(fg._section_total("Total Equity, Trading, and Liabilities", etl))
    body.append(fg._spacer())
    body.append(fg._section_header("Retained Earnings"))
    for rows, _t in sections["RE"]:
        body += rows
    re_total = sum(t for _r, t in sections["RE"])
    body.append(fg._section_total("Total Retained Earnings", re_total))
    body.append(fg._spacer())
    body.append(fg._section_total("Imbalance Amount", round(totals["Assets"] - etl - re_total, 2)))
    return fg._wrap("SYN Balance Sheet", "\n".join(body))


def _nodes(tree):
    return sorted((n.guid, n.path, n.section, round(n.total, 2), n.qty, n.symbol) for n in tree.all_nodes())


BOOKS = ["syn_ind", "syn_huf"]


@pytest.mark.parametrize("name", BOOKS)
def test_the_book_tree_is_the_export_tree(name):
    book = pg.parse_book(FIXTURES / f"{name}.gnucash")
    asof = date(2025, 3, 31)
    from_html = pe.parse_html(export_html(book, asof))
    from_book = book_tree.tree_from_book(book, asof)
    assert _nodes(from_book) == _nodes(from_html) and len(_nodes(from_book)) > 5
    assert from_book.section_totals == pytest.approx(from_html.section_totals)
    assert from_book.imbalance == pytest.approx(from_html.imbalance) == 0.0
    assert ({k: [r.path for r in v] for k, v in from_book.section_roots.items()}
            == {k: [r.path for r in v] for k, v in from_html.section_roots.items() if v})


def test_the_equivalence_is_not_vacuous_a_changed_book_gives_a_different_tree():                # NEGATIVE
    book = pg.parse_book(FIXTURES / "syn_ind.gnucash")
    a = _nodes(book_tree.tree_from_book(book, date(2025, 3, 31)))
    b = _nodes(pe.parse_html(export_html(book, date(2024, 6, 30))))
    assert a != b


def test_postings_after_the_date_are_left_out_of_the_tree():                                     # NEGATIVE
    book = pg.parse_book(FIXTURES / "syn_ind.gnucash")
    early = book_tree.tree_from_book(book, date(2024, 4, 30))
    late = book_tree.tree_from_book(book, date(2025, 3, 31))
    assert early.section_totals["Assets Accounts"] != late.section_totals["Assets Accounts"]
    assert len(list(early.all_nodes())) < len(list(late.all_nodes()))      # empty accounts left out


# ---------------------------------------------------------------------------
# The screen's setup
# ---------------------------------------------------------------------------

def _entities(data_root: Path, *, books: dict | None = None, folder_name: str | None = None, pan=PAN,
              key="SYN-IND"):
    d = data_root / "itr"
    d.mkdir(parents=True, exist_ok=True)
    body = {"name": "Synthetic Individual", "pan": pan, "status": "Individual", "residency": "Resident"}
    if books:
        body["books"] = books
    if folder_name is not None:
        body["folder_name"] = folder_name
    (d / "entities.yaml").write_text(yaml.safe_dump({key: body}), encoding="utf-8")


def _mapping(data_root: Path, key="SYN-IND", retag_adv=False, name="syn_ind"):
    mdir = data_root / "itr" / "mappings"
    mdir.mkdir(parents=True, exist_ok=True)
    entries = yaml.safe_load((FIXTURES / f"{name}.mapping.yaml").read_text(encoding="utf-8"))
    if retag_adv:
        for e in entries:
            if e["path"] == "Expense/TDS on Salary":
                e["tag"] = "TAXPAID_ADV"
    (mdir / f"{key}.mapping.yaml").write_text(yaml.safe_dump(entries), encoding="utf-8")


def _settings(tmp_path: Path, root: Path | None) -> Path:
    p = tmp_path / "settings" / "config.yaml"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(yaml.safe_dump({"drive_accounts_root": str(root)} if root else {}), encoding="utf-8")
    return p


@pytest.fixture()
def screen(tmp_path, monkeypatch):
    data_root = tmp_path / "Data"
    accounts = tmp_path / "Accounts"
    accounts.mkdir()
    _entities(data_root, books={PRIOR: str(FIXTURES / "syn_ind.gnucash"), "2024-25": str(FIXTURES / "syn_ind.gnucash")})
    _mapping(data_root)
    monkeypatch.setattr(ui_mod._config_mod, "data_root_dir", lambda: data_root)
    monkeypatch.setattr(ui_mod._config_mod, "PORTABLE_CONFIG_PATH", _settings(tmp_path, accounts))
    monkeypatch.setattr(ui_mod, "_find_in_upload_folder", lambda raw: Path(raw))
    monkeypatch.setattr(ui_mod, "_today", lambda: date(2026, 12, 18))
    opened = []
    real = pg.parse_book
    monkeypatch.setattr(pg, "parse_book", lambda p, *a, **k: opened.append(str(p)) or real(p, *a, **k))
    both = pg.parse_book_and_closing
    monkeypatch.setattr(pg, "parse_book_and_closing", lambda p: opened.append(str(p)) or both(p))
    return data_root, accounts, opened


def _write(folder: Path, payload, name="ret.json") -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    return _write_json(folder, payload, name)


def _folder(accounts: Path, fy=PRIOR, name="SYN-IND") -> Path:
    d = accounts / fy / name
    d.mkdir(parents=True, exist_ok=True)
    return d


def _fetch(ret=None, fy=FY, entity="SYN-IND"):
    return ui_mod._handle_fetch_last_year(ret, entity, fy, "new")


def _untouched(out) -> bool:
    return all(isinstance(v, dict) and v.get("__type__") == "update" for v in out[:-1])


def _values(out):
    return dict(zip(ui_mod._LY_FIELDS, out[:-1]))


# ---------------------------------------------------------------------------
# Last year: the three sources, in order
# ---------------------------------------------------------------------------

def test_last_year_fills_from_a_return_found_in_accounts_with_no_upload(screen, tmp_path):
    _data, accounts, opened = screen
    _write(_folder(accounts), _itr3(with_business=False), "filed_by_ca.json")
    out = _fetch()
    v = _values(out)
    assert v["salary_ly"] == 1_200_000 and v["rent_ly"] == 60_000 and v["method"] == "last_year"
    assert "the filed return found in Accounts (filed_by_ca.json)" in out[-1]
    assert opened == []                                   # the book is not read when a return is found


def test_last_year_fills_from_the_book_when_there_is_no_return(screen):
    _data, accounts, opened = screen
    out = _fetch()
    assert _values(out)["method"] == "last_year" and _values(out)["salary_ly"] > 0
    assert "**the registered book**" in out[-1]
    assert "no return for 2024-25 was found in the Accounts folder" in out[-1] or "no 2024-25 folder" in out[-1]
    assert opened and set(opened) == {str(FIXTURES / "syn_ind.gnucash")}


def test_an_upload_wins_over_a_passing_return_found_in_accounts(screen, tmp_path):
    _data, accounts, _opened = screen
    _write(_folder(accounts), _itr3(salary=900_000), "in_accounts.json")
    up = _write(tmp_path, _itr3(salary=1_100_000), "my_upload.json")
    out = _fetch(str(up))
    assert _values(out)["salary_ly"] == 1_100_000 and "**your upload**" in out[-1]
    assert "in_accounts.json" not in out[-1]


def test_a_bad_upload_does_not_fall_to_accounts_or_the_book(screen, tmp_path):                  # NEGATIVE
    _data, accounts, opened = screen
    _write(_folder(accounts), _itr3(), "in_accounts.json")
    out = _fetch(str(_write(tmp_path, _itr3(pan=OTHER_PAN), "up.json")))
    assert _untouched(out) and "different PAN" in out[-1] and opened == []


def test_a_return_with_an_odd_file_name_is_used(screen):
    _data, accounts, _o = screen
    _write(_folder(accounts) / "scans" / "2023 old", _itr3(), "x1.json")
    out = _fetch()
    assert "x1.json" in out[-1] and _values(out)["salary_ly"] == 1_200_000


def test_a_return_for_another_pan_or_year_is_never_taken_from_accounts(screen):                  # NEGATIVE
    _data, accounts, opened = screen
    f = _folder(accounts)
    _write(f, _itr3(pan=OTHER_PAN), "ITR_2024-25_filed_return.json")
    _write(f, _itr3(ay="2026"), "return_AY2025.json")
    out = _fetch()
    assert "**the registered book**" in out[-1] and "ITR_2024-25" not in out[-1] and "return_AY2025" not in out[-1]
    assert opened                                       # it went on to the book


def test_a_sibling_entitys_folder_is_never_read(screen, monkeypatch):                            # NEGATIVE
    _data, accounts, _o = screen
    _write(_folder(accounts, name="SYN-OTHER"), _itr3(), "theirs.json")
    seen = []
    import filed_return
    real = filed_return.parse_filed_return
    monkeypatch.setattr(filed_return, "parse_filed_return", lambda p, k: seen.append(str(p)) or real(p, k))
    _folder(accounts)
    out = _fetch()
    assert seen == [] and "theirs.json" not in out[-1] and "**the registered book**" in out[-1]


def test_two_passing_returns_fill_nothing_and_list_both(screen):                                 # NEGATIVE
    _data, accounts, opened = screen
    f = _folder(accounts)
    _write(f, _itr3(), "a_return.json")
    _write(f / "copy", _itr3(), "b_return_copy.json")
    out = _fetch()
    assert _untouched(out) and "a_return.json" in out[-1] and "b_return_copy.json" in out[-1]
    assert "Nothing was filled" in out[-1] and "Upload" in out[-1] and opened == []


@pytest.mark.parametrize("case", ["no_root", "missing_folder", "broken_json", "oversized", "too_deep", "too_many"])
def test_trouble_in_accounts_falls_back_to_the_book_and_never_crashes(screen, tmp_path, monkeypatch, case):   # NEGATIVE
    _data, accounts, opened = screen
    if case == "no_root":
        monkeypatch.setattr(ui_mod._config_mod, "PORTABLE_CONFIG_PATH", _settings(tmp_path, None))
        _write(_folder(accounts), _itr3(), "r.json")
    elif case == "missing_folder":
        pass
    elif case == "broken_json":
        (_folder(accounts) / "r.json").write_text("{not json", encoding="utf-8")
    elif case == "oversized":
        _write(_folder(accounts), _itr3(), "r.json")
        monkeypatch.setattr(acc_mod, "MAX_BYTES", 100)
    elif case == "too_deep":
        deep = _folder(accounts)
        for i in range(acc_mod.MAX_DEPTH + 1):
            deep = deep / f"d{i}"
        _write(deep, _itr3(), "r.json")
    elif case == "too_many":
        f = _folder(accounts)
        monkeypatch.setattr(acc_mod, "MAX_FILES", 2)
        for i in range(2):
            (f / f"a{i}.json").write_text("{}", encoding="utf-8")
        _write(f, _itr3(), "z_the_real_one.json")
    out = _fetch()
    assert "**the registered book**" in out[-1] and opened and not _untouched(out)


def test_a_folder_name_with_dots_or_a_separator_is_refused_and_reads_nothing(screen, tmp_path):   # NEGATIVE
    data_root, accounts, opened = screen
    _write(_folder(accounts, name="SYN-OTHER"), _itr3(), "theirs.json")
    for bad in ("../SYN-OTHER", "SYN-OTHER/x", "a\\b", ".."):
        _entities(data_root, books={PRIOR: str(FIXTURES / "syn_ind.gnucash")}, folder_name=bad)
        assert configs.check_folder_name(bad)
        folder, why = configs.entity_accounts_folder("SYN-IND", bad, PRIOR, ui_mod._config_mod.PORTABLE_CONFIG_PATH)
        assert folder is None and "folder name" in why
        out = _fetch()
        assert "theirs.json" not in out[-1] and "**the registered book**" in out[-1]


def test_the_shared_folder_rule_matches_year_end_close(tmp_path):
    root = tmp_path / "A"
    (root / PRIOR / "Fam One").mkdir(parents=True)
    (root / PRIOR / "SYN-IND").mkdir(parents=True)
    s = _settings(tmp_path, root)
    assert configs.entity_accounts_folder("SYN-IND", "Fam One", PRIOR, s)[0] == root / PRIOR / "Fam One"
    assert configs.entity_accounts_folder("SYN-IND", "", PRIOR, s)[0] == root / PRIOR / "SYN-IND"
    assert configs.effective_folder_name("SYN-IND", " ")[1] is None
    assert configs.effective_folder_name("SYN-IND", "x/y")[1] == "the entity's folder name (Entities screen)"


def _snap(root: Path):
    return {str(p.relative_to(root)): (hashlib.sha256(p.read_bytes()).hexdigest(), p.stat().st_mtime_ns)
            for p in sorted(root.rglob("*")) if p.is_file()}


def test_reading_last_year_changes_nothing_in_accounts_or_the_book(screen):                      # NEGATIVE
    data_root, accounts, _o = screen
    _write(_folder(accounts), _itr3(), "r.json")
    (accounts / PRIOR / "SYN-IND" / "sub").mkdir()
    book = FIXTURES / "syn_ind.gnucash"
    before = (_snap(accounts), _snap(data_root), hashlib.sha256(book.read_bytes()).hexdigest(), book.stat().st_mtime_ns,
              sorted(str(p) for p in accounts.rglob("*")))
    _fetch()
    _fetch(None)
    after = (_snap(accounts), _snap(data_root), hashlib.sha256(book.read_bytes()).hexdigest(), book.stat().st_mtime_ns,
             sorted(str(p) for p in accounts.rglob("*")))
    assert before == after


# ---------------------------------------------------------------------------
# The three handlers give the same figures as the old export path
# ---------------------------------------------------------------------------

def _html_path_tree(tmp_path, book_path, asof):
    html = tmp_path / "export.html"
    html.write_text(export_html(pg.parse_book(book_path), asof), encoding="utf-8")
    return pe.parse_file(str(html))


def _resolve(data_root, tree):
    mp = data_root / "itr" / "mappings" / "SYN-IND.mapping.yaml"
    loaded = configs.load_mapping(mp, known_paths={n.guid: n.path for n in tree.all_nodes() if n.guid})
    return mapping_engine.resolve_tree(tree, loaded)


def test_last_year_from_the_book_equals_last_year_from_the_export(screen, tmp_path):
    data_root, _acc, _o = screen
    book_path = str(FIXTURES / "syn_ind.gnucash")
    book = pg.parse_book(book_path)
    tree = _html_path_tree(tmp_path, book_path, date(2025, 3, 31))
    result = _resolve(data_root, tree)
    rules = rules_engine.load_rules([RULES_DIR], PRIOR)
    ly = ly_mod.from_book(result.resolved, sch._node_by_guid(tree), book, PRIOR, rules, "new")
    scratch = adv.EstimateInput(entity_name="SYN-IND", fy=FY, regime="new")
    ly_mod.apply(scratch, ly)
    out = _fetch()
    assert tuple(out[:-1]) == tuple(ui_mod._ly_to_form(scratch))
    assert _values(out)["salary_ly"] > 0


def test_prefill_from_the_book_equals_prefill_from_the_export(screen, tmp_path, monkeypatch):
    data_root, _acc, _o = screen
    monkeypatch.setattr(ui_mod, "_today", lambda: date(2025, 6, 30))       # after the year ends -> 31 March
    book_path = str(FIXTURES / "syn_ind.gnucash")
    book = pg.parse_book(book_path)
    tree = _html_path_tree(tmp_path, book_path, date(2025, 3, 31))
    result = _resolve(data_root, tree)
    rules = rules_engine.load_rules([RULES_DIR], PRIOR)
    want = adv.from_book(resolved=result.resolved, node_by_guid=sch._node_by_guid(tree), book=book, fy=PRIOR,
                         rules=rules, entity_name="SYN-IND", regime="new", status="Individual", dob=None,
                         scrips=None, fmv_tables=sch.load_fmv_tables())
    ref = ui_mod._input_to_form(want)[:-len(ui_mod._LY_FIELDS)]
    *form, msg = ui_mod._handle_prefill_from_book(PRIOR, "new", "Individual", "SYN-IND")
    assert tuple(form[:len(ref)]) == tuple(ref)
    assert "book read up to 31 Mar 2025" in msg
    assert any(abs(x) > 0 for x in ref if isinstance(x, float))


def _adv_book(tmp_path, *, net_zero=False) -> Path:
    g = lambda s: fg._guid(f"SYN-IND:{s}")  # noqa: E731
    root = g("Root")
    accounts = [
        fg._gnc_account(root, "Root Account", "ROOT", None),
        fg._gnc_account(g("Expense"), "Expense", "EXPENSE", root),
        fg._gnc_account(g("TDS on Salary"), "TDS on Salary", "EXPENSE", g("Expense")),
        fg._gnc_account(g("HDFC Bank"), "HDFC Bank - SYN001", "ASSET", root),
    ]

    def pay(seed, iso, value):
        return fg._gnc_txn(g(seed), iso, f"advance tax {seed}", [
            fg._gnc_split(g(seed + "-a"), value, value, g("TDS on Salary")),
            fg._gnc_split(g(seed + "-b"), -value, -value, g("HDFC Bank")),
        ])

    txns = ([pay("p1", "2024-06-14", 5000.0), pay("refund", "2024-09-01", -5000.0)] if net_zero else
            [pay("p1", "2024-06-14", 15000.0), pay("p2", "2024-09-14", 20000.0)])
    path = tmp_path / ("zero.gnucash" if net_zero else "adv.gnucash")
    path.write_text(fg._gnc_document(accounts, txns), encoding="utf-8")
    return path


def _fill_screen(tmp_path, monkeypatch, book: Path, today=date(2026, 12, 18)):
    data_root = tmp_path / "DataF"
    _entities(data_root, books={"2024-25": str(book)})
    _mapping(data_root, retag_adv=True)
    monkeypatch.setattr(ui_mod._config_mod, "data_root_dir", lambda: data_root)
    monkeypatch.setattr(ui_mod, "_today", lambda: today)
    return data_root


def test_fill_from_the_book_equals_fill_from_the_export(tmp_path, monkeypatch):
    book_path = _adv_book(tmp_path)
    data_root = _fill_screen(tmp_path, monkeypatch, book_path)
    tree = _html_path_tree(tmp_path, str(book_path), date(2025, 3, 31))
    want = sch.build_advance_tax_payments(_resolve(data_root, tree).resolved, pg.parse_book(book_path), "2024-25")
    md, _box, _state = ui_mod._handle_fill_from_book("SYN-IND", "2024-25")
    lines = ui_mod._paid_mod().load_paid("SYN-IND", "2024-25", data_root=str(data_root))
    assert want == [(date(2024, 6, 14), 15000.0), (date(2024, 9, 14), 20000.0)]
    assert [(x["date"], x["amount"]) for x in lines] == [(d.isoformat(), a) for d, a in want]
    assert "Book read up to 31 Mar 2025" in md


def test_an_advance_tax_account_that_nets_to_zero_still_has_its_dated_lines_filled(tmp_path, monkeypatch):   # NEGATIVE
    book_path = _adv_book(tmp_path, net_zero=True)
    data_root = _fill_screen(tmp_path, monkeypatch, book_path)
    # the export (and the tree without keep_zero) drops an account that nets to zero ...
    assert not [n for n in book_tree.tree_from_book(pg.parse_book(book_path), date(2025, 3, 31)).all_nodes()
                if n.name == "TDS on Salary"]
    # ... Fill from book keeps it
    ui_mod._handle_fill_from_book("SYN-IND", "2024-25")
    lines = ui_mod._paid_mod().load_paid("SYN-IND", "2024-25", data_root=str(data_root))
    assert [(x["date"], x["amount"]) for x in lines] == [("2024-06-14", 5000.0), ("2024-09-01", -5000.0)]


def test_a_future_year_fills_nothing_and_says_why(tmp_path, monkeypatch):                          # NEGATIVE
    book_path = _adv_book(tmp_path)
    data_root = tmp_path / "DataF"
    _entities(data_root, books={"2027-28": str(book_path)})
    _mapping(data_root, retag_adv=True)
    monkeypatch.setattr(ui_mod._config_mod, "data_root_dir", lambda: data_root)
    monkeypatch.setattr(ui_mod, "_today", lambda: date(2026, 12, 18))
    md, _b, _s = ui_mod._handle_fill_from_book("SYN-IND", "2027-28")
    assert "has not started yet" in md and "Nothing was filled" in md
    assert not (data_root / "advance_tax").exists()
    *form, msg = ui_mod._handle_prefill_from_book("2027-28", "new", "Individual", "SYN-IND")
    assert "has not started yet" in msg and "Nothing was prefilled" in msg
    assert all(isinstance(v, dict) and v.get("__type__") == "update" for v in form)


def test_the_clock_after_the_year_end_uses_31_march_and_inside_the_year_uses_today(monkeypatch):
    monkeypatch.setattr(ui_mod, "_today", lambda: date(2026, 12, 18))
    assert ui_mod._book_as_of("2024-25") == (date(2025, 3, 31), "")
    assert ui_mod._book_as_of("2026-27")[0] == date(2026, 12, 18)
    monkeypatch.setattr(ui_mod, "_today", lambda: date(2026, 3, 31))
    assert ui_mod._book_as_of("2025-26")[0] == date(2026, 3, 31)
    assert ui_mod._book_as_of("2026-27")[0] is None


def test_a_posting_dated_after_today_is_not_counted_in_prefill(tmp_path, monkeypatch):            # NEGATIVE
    g = lambda s: fg._guid(f"SYN-IND:{s}")  # noqa: E731
    root = g("Root")
    accounts = [
        fg._gnc_account(root, "Root Account", "ROOT", None),
        fg._gnc_account(g("Income"), "Income", "INCOME", root),
        fg._gnc_account(g("Salary"), "Salary", "INCOME", g("Income")),
        fg._gnc_account(g("HDFC Bank"), "HDFC Bank - SYN001", "ASSET", root),
    ]

    def sal(seed, iso, value):
        return fg._gnc_txn(g(seed), iso, seed, [
            fg._gnc_split(g(seed + "-a"), -value, -value, g("Salary")),
            fg._gnc_split(g(seed + "-b"), value, value, g("HDFC Bank")),
        ])

    book = tmp_path / "sal.gnucash"
    book.write_text(fg._gnc_document(accounts, [sal("s1", "2024-12-01", 100000.0),
                                               sal("s2", "2025-02-10", 50000.0)]), encoding="utf-8")
    data_root = tmp_path / "DataS"
    _entities(data_root, books={"2024-25": str(book)})
    _mapping(data_root)
    monkeypatch.setattr(ui_mod._config_mod, "data_root_dir", lambda: data_root)
    fields = list(ui_mod._FORM_FIELDS)

    def salary_to_date(today):
        monkeypatch.setattr(ui_mod, "_today", lambda: today)
        *form, msg = ui_mod._handle_prefill_from_book("2024-25", "new", "Individual", "SYN-IND")
        return form[fields.index("salary_actual")], msg

    early, msg_early = salary_to_date(date(2025, 1, 15))
    full, msg_full = salary_to_date(date(2025, 6, 1))
    assert full > early > 0
    assert "book read up to 15 Jan 2025" in msg_early and "book read up to 31 Mar 2025" in msg_full


# ---------------------------------------------------------------------------
# The screen
# ---------------------------------------------------------------------------

def _built():
    import gradio as gr
    with gr.Blocks() as demo:
        ui_mod.render()
    return gr, demo


def test_no_html_file_box_is_left_on_the_advance_tax_tab():                                        # NEGATIVE
    gr, demo = _built()
    boxes = [b for b in demo.blocks.values() if isinstance(b, gr.File)]
    assert boxes, "the return and foreign-report boxes remain"
    for b in boxes:
        types = [t.lower() for t in (b.file_types or [])]
        assert ".html" not in types and ".htm" not in types
        assert b.interactive is True
    assert {".json", ".xlsx"} <= {t.lower() for b in boxes for t in (b.file_types or [])}


def test_nothing_on_the_tab_or_in_its_help_asks_for_an_export():                                   # NEGATIVE
    gr, demo = _built()
    texts = []
    for b in demo.blocks.values():
        for attr in ("value", "label", "info", "placeholder"):
            v = getattr(b, attr, None)
            if isinstance(v, str):
                texts.append(v)
    texts.append((ROOT / "docs" / "guides" / "Advance-Tax-Guide.md").read_text(encoding="utf-8"))
    blob = "\n".join(texts).lower()
    for phrase in ("balance-sheet", "balance sheet", "html export", "eguile"):
        assert phrase not in blob, phrase


def test_the_handlers_take_no_export_argument():                                                   # NEGATIVE
    import inspect
    for fn in (ui_mod._handle_fetch_last_year, ui_mod._handle_prefill_from_book, ui_mod._handle_fill_from_book):
        assert not [p for p in inspect.signature(fn).parameters if "html" in p]
