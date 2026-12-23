"""KRC-06: the broker-bills step checks the accounts it posts to against the book
before it writes anything, and reads the same settings file as the Review tab.
Made-up books, bills and accounts only; the real script runs as its own process.
"""
from __future__ import annotations

import csv
import subprocess
import sys
from pathlib import Path

import pytest

import test_krc_gnucash_flags_charges as base
from agents.registry import discover

SCRIPT = base.SCRIPT
BROKER = "Assets:Broker"
STK = "Assets:Investments:Stocks:ALPHA STEEL"
GOOD = {"broker": BROKER, "slbs_income": "Income:SLBS",
        "ltcg": "Income:LTCG", "stcg": "Income:STCG"}


def _book(path: Path, *, drop=(), extra=()):
    """A made-up book. `drop` removes a standard account by name; `extra` adds
    (name, id, type, parent id, slots) rows."""
    rows = [
        ("Root Account", "root", "ROOT", None, ()),
        ("Assets", "as", "ASSET", "root", [("placeholder", "true")]),
        ("Broker", "br", "BANK", "as", ()),
        ("Investments", "inv", "ASSET", "as", [("placeholder", "true")]),
        ("Stocks", "stk", "ASSET", "inv", [("placeholder", "true")]),
        ("ALPHA STEEL", "s1", "STOCK", "stk", ()),
        ("Income", "inc", "INCOME", "root", [("placeholder", "true")]),
        ("SLBS", "sl", "INCOME", "inc", ()),
        ("LTCG", "lt", "INCOME", "inc", ()),
        ("STCG", "st", "INCOME", "inc", ()),
        ("Expenses", "ex", "EXPENSE", "root", [("placeholder", "true")]),
        ("Demat Charges", "ex1", "EXPENSE", "ex", ()),
        # accounts the tests point the settings at
        ("Header", "hd", "ASSET", "as", [("placeholder", "true")]),
        ("Hidden Broker", "hb", "BANK", "as", [("hidden", "true")]),
        ("Old", "old", "ASSET", "as", [("hidden", "true")]),
        ("Broker Under Old", "bo", "BANK", "old", ()),
        ("Tax Broker", "tb", "BANK", "as", [("tax-related", "true")]),
        ("Hidden Gain", "hg", "INCOME", "inc", [("hidden", "true")]),
    ]
    rows = [r for r in rows if r[0] not in drop] + list(extra)
    path.write_text(f'<?xml version="1.0"?><gnc-v2 {base._NS}><gnc:book version="2.0.0">'
                    + "".join(base._acct(n, i, t, p, s) for n, i, t, p, s in rows)
                    + "</gnc:book></gnc-v2>", encoding="utf-8")
    return path


def _bill(cn, typ, date, sec, qty, net, direction):
    return [cn, typ, date, "S1", sec, qty, net, direction]


BUY_OLD = _bill("P1", "TRADE", "2024-01-01", "ALPHA STEEL", 10, 600.0, "Payable")
BUY_NEW = _bill("P2", "TRADE", "2025-06-01", "ALPHA STEEL", 10, 600.0, "Payable")
SELL_LONG = _bill("S1", "TRADE", "2025-07-01", "ALPHA STEEL", 10, 700.0, "Receivable")
SELL_SHORT = _bill("S2", "TRADE", "2025-07-01", "ALPHA STEEL", 10, 700.0, "Receivable")
SLBM = _bill("L1", "SLBM", "2025-06-10", "ALPHA STEEL", None, 25.0, "")


def _settings(tmp_path, accounts=None, name="cfg.yaml"):
    acc = dict(GOOD)
    acc.update(accounts or {})
    lines = ["accounts:"] + [f"  {k}: {v}" for k, v in acc.items()]
    p = tmp_path / name
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return p


def _run(tmp_path, bills, accounts=None, *, drop=(), extra_rows=(), args=(), ledger=(),
         raw_settings=None):
    book = _book(tmp_path / "b.gnucash", drop=drop, extra=extra_rows)
    x = base._bills_xlsx(tmp_path / "bills.xlsx", bills, list(ledger))
    if raw_settings is not None:
        cfg = tmp_path / "cfg.yaml"
        cfg.write_text(raw_settings, encoding="utf-8")
    else:
        cfg = _settings(tmp_path, accounts)
    out = tmp_path / "out"
    r = subprocess.run([sys.executable, str(SCRIPT), str(x), str(book), str(out), str(cfg),
                        *args], capture_output=True, text=True)
    return r, out, cfg


def _files(out: Path):
    return sorted(p.name for p in out.rglob("*") if p.is_file()) if out.exists() else []


def _stopped(r, out, cfg, *keys):
    assert r.returncode == 1, r.stdout + r.stderr
    assert "RED FLAG - Nothing was written" in r.stderr
    for k in keys:
        assert f"{k} = " in r.stderr
    assert str(cfg.resolve()) in r.stderr
    assert _files(out) == [], "a stopped run must leave no file"


# ---------------------------------------------------------------- the broker

@pytest.mark.parametrize("setting,drop", [
    ("Assets:Nowhere", ()),                       # missing
    ("Assets:Hidden Broker", ()),                 # hidden
    ("Assets:Header", ()),                        # placeholder
    ("Assets:Old:Broker Under Old", ()),          # under a hidden parent
])
def test_NEGATIVE_a_broker_account_that_cannot_be_used_stops_the_run(tmp_path, setting, drop):
    r, out, cfg = _run(tmp_path, [BUY_NEW], {"broker": setting}, drop=drop)
    _stopped(r, out, cfg, "broker")
    assert setting in r.stderr
    assert not (out / "run_info.json").exists()


def test_the_message_says_why_for_each_kind_of_bad_account(tmp_path):
    for setting, why in [("Assets:Nowhere", "not in this book."),
                         ("Assets:Hidden Broker", "hidden in the book."),
                         ("Assets:Header", "a placeholder account in the book."),
                         ("Assets:Old:Broker Under Old", "under a hidden parent (Old).")]:
        sub = tmp_path / setting.replace(":", "_").replace(" ", "_")
        sub.mkdir()
        r, out, cfg = _run(sub, [BUY_NEW], {"broker": setting})
        assert f'broker = "{setting}": {why}' in r.stderr, r.stderr


def test_the_message_shape_for_one_account(tmp_path):
    r, out, cfg = _run(tmp_path, [BUY_NEW], {"broker": "Assets:Nowhere"})
    assert r.stderr.startswith("RED FLAG - Nothing was written: this run posts to 1 account "
                               "that cannot be used.\n")
    assert 'Correct it under "accounts:" in ' in r.stderr
    assert "save and close the book, then run again." in r.stderr


# ----------------------------------------------------------------- slbs_income

def test_NEGATIVE_a_missing_slbs_income_stops_a_run_with_an_slbm_bill(tmp_path):
    r, out, cfg = _run(tmp_path, [BUY_NEW, SLBM], {"slbs_income": "Income:Nowhere"})
    _stopped(r, out, cfg, "slbs_income")
    assert "broker = " not in r.stderr


def test_a_missing_slbs_income_does_not_matter_without_an_slbm_bill(tmp_path):
    r, out, cfg = _run(tmp_path, [BUY_NEW], {"slbs_income": "Income:Nowhere"})
    assert r.returncode == 0, r.stdout + r.stderr
    assert (out / "Purchase.csv").is_file()
    assert "Income:Nowhere" not in r.stdout + r.stderr


# ------------------------------------------------------------------ ltcg, stcg

def test_NEGATIVE_a_missing_ltcg_stops_a_run_with_a_long_term_gain(tmp_path):
    r, out, cfg = _run(tmp_path, [BUY_OLD, SELL_LONG], {"ltcg": "Income:Nowhere"})
    _stopped(r, out, cfg, "ltcg")
    assert "stcg = " not in r.stderr


def test_a_missing_ltcg_does_not_stop_a_run_with_only_a_short_term_gain(tmp_path):
    r, out, cfg = _run(tmp_path, [BUY_NEW, SELL_SHORT], {"ltcg": "Income:Nowhere"})
    assert r.returncode == 0, r.stdout + r.stderr
    assert (out / "Sale.csv").is_file()
    assert "Income:Nowhere" not in r.stdout + r.stderr


def test_NEGATIVE_a_missing_stcg_stops_a_run_with_a_short_term_gain(tmp_path):
    r, out, cfg = _run(tmp_path, [BUY_NEW, SELL_SHORT], {"stcg": "Income:Nowhere"})
    _stopped(r, out, cfg, "stcg")
    assert "ltcg = " not in r.stderr


def test_a_missing_stcg_does_not_stop_a_run_with_only_a_long_term_gain(tmp_path):
    r, out, cfg = _run(tmp_path, [BUY_OLD, SELL_LONG], {"stcg": "Income:Nowhere"})
    assert r.returncode == 0, r.stdout + r.stderr
    assert (out / "Sale.csv").is_file()
    assert "Income:Nowhere" not in r.stdout + r.stderr


def test_a_hidden_gain_account_stops_the_run_that_posts_to_it(tmp_path):
    r, out, cfg = _run(tmp_path, [BUY_OLD, SELL_LONG], {"ltcg": "Income:Hidden Gain"})
    _stopped(r, out, cfg, "ltcg")
    assert 'ltcg = "Income:Hidden Gain": hidden in the book.' in r.stderr


# ----------------------------------------------------------------------- misc

def test_two_bad_accounts_are_both_named_in_one_message(tmp_path):
    r, out, cfg = _run(tmp_path, [BUY_OLD, SELL_LONG],
                       {"broker": "Assets:Nowhere", "ltcg": "Income:Hidden Gain"})
    _stopped(r, out, cfg, "broker", "ltcg")
    assert "this run posts to 2 accounts that cannot be used." in r.stderr
    assert 'Correct them under "accounts:"' in r.stderr


@pytest.mark.parametrize("raw", [
    "accounts:\n  broker: ''\n",                       # empty text
    "accounts:\n  broker:\n",                          # null
    "accounts:\n  broker: 7\n",                        # not text
    "accounts:\n  broker: 'Root Account:Assets:Broker'\n",   # with the root name
])
def test_NEGATIVE_an_empty_null_or_odd_broker_setting_stops_the_run(tmp_path, raw):
    r, out, cfg = _run(tmp_path, [BUY_NEW], raw_settings=raw)
    _stopped(r, out, cfg, "broker")


def test_a_tax_related_broker_account_does_not_stop_the_run(tmp_path):
    r, out, cfg = _run(tmp_path, [BUY_NEW], {"broker": "Assets:Tax Broker"})
    assert r.returncode == 0, r.stdout + r.stderr
    assert (out / "Purchase.csv").is_file()
    assert "RED FLAG - Nothing was written" not in r.stderr


def test_a_run_with_good_accounts_prints_no_account_line(tmp_path):
    r, out, cfg = _run(tmp_path, [BUY_OLD, SELL_LONG, SLBM])
    assert r.returncode == 0, r.stdout + r.stderr
    assert "cannot be used" not in r.stdout + r.stderr
    rows = list(csv.reader(open(out / "Purchase.csv", encoding="utf-8")))
    assert any(BROKER in " ".join(x) for x in rows)


DEMAT_LEDGER = base.GOOD_LEDGER
DEMAT_ARGS = ["--entity", "ent1", "--demat-account", "Expenses:Demat Charges"]


def test_NEGATIVE_a_stopped_run_leaves_the_settings_file_byte_identical(tmp_path):
    first = tmp_path / "stopped"
    first.mkdir()
    r, out, cfg = _run(first, base.BUY, {"broker": "Assets:Nowhere"}, args=DEMAT_ARGS,
                       ledger=DEMAT_LEDGER)
    before = cfg.read_bytes()
    _stopped(r, out, cfg, "broker")
    assert cfg.read_bytes() == before
    # control: the same run with a usable broker DOES remember the demat account,
    # so the check above is not blind to a write
    second = tmp_path / "ok"
    second.mkdir()
    r2, out2, cfg2 = _run(second, base.BUY, args=DEMAT_ARGS, ledger=DEMAT_LEDGER)
    assert r2.returncode in (0, 2), r2.stdout + r2.stderr
    assert "demat_expense_accounts" in cfg2.read_text(encoding="utf-8")


def test_NEGATIVE_the_agent_returns_the_stop_as_an_error_text(tmp_path):
    from agents.skill_krc_gnucash import agent
    book = _book(tmp_path / "b.gnucash")
    x = base._bills_xlsx(tmp_path / "bills.xlsx", [BUY_NEW], [])
    cfg = _settings(tmp_path, {"broker": "Assets:Nowhere"})
    res = agent.run(str(x), str(book), str(tmp_path / "out"), settings_path=str(cfg))
    assert isinstance(res, str) and res.startswith("ERROR:")
    assert "RED FLAG" in res
    assert _files(tmp_path / "out") == []


# ------------------------------------------------- the settings file the run reads

def _krc_skill():
    return next(s for s in discover(refresh=True)
                if Path(s.manifest_path).parent.name == "skill_krc_gnucash")


def test_the_run_reads_the_settings_file_the_review_tab_writes(tmp_path, monkeypatch):
    from ui.tabs import _generic
    from ui.tabs import krc_gnucash_review as review
    from agents.skill_krc_gnucash import agent
    data = tmp_path / "Data"
    (data / "settings").mkdir(parents=True)
    # a security alias only this settings file knows: the bill's name matches nothing
    alias_cfg = data / "settings" / "krc_gnucash_config.yaml"
    alias_cfg.write_text(
        "accounts:\n  broker: Assets:Broker\n  slbs_income: Income:SLBS\n"
        "  ltcg: Income:LTCG\n  stcg: Income:STCG\n"
        f"security_aliases:\n  \"XYZ INDUSTRIES\": \"{STK}\"\n", encoding="utf-8")
    monkeypatch.setattr(_generic._config, "data_root_dir", lambda: data)
    monkeypatch.setattr(review._config_mod, "data_root_dir", lambda: data)
    monkeypatch.chdir(data)           # the launcher starts the app inside the Data folder
    book = _book(tmp_path / "b.gnucash")
    x = base._bills_xlsx(tmp_path / "bills.xlsx",
                         [_bill("P9", "TRADE", "2025-06-01", "XYZ INDUSTRIES", 10, 600.0,
                                "Payable")], [])
    out = tmp_path / "out"
    kwargs = _generic.build_run_kwargs(
        _krc_skill(), {"bills_xlsx": str(x), "gnucash_path": str(book), "entity": "",
                       "demat_expense_account": ""}, out, "cfg", "", "wd")
    assert Path(kwargs["settings_path"]) == alias_cfg == review._config_path()
    res = agent.run(**kwargs)
    assert not str(res).startswith("ERROR"), res
    rows = list(csv.reader(open(out / "Purchase.csv", encoding="utf-8")))
    assert any(STK in " ".join(r) for r in rows), rows
    assert not (data / "Data").exists(), "the run must not create Data/Data"


def test_NEGATIVE_the_skill_manifest_passes_the_settings_file(tmp_path):
    ra = _krc_skill().run_args
    assert ra.get("settings_path") == "{data_root}/settings/krc_gnucash_config.yaml"
