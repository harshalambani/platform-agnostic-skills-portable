"""UI-62: a run that writes no file on purpose no longer shows an error above the right answer.

Made-up statements and books only; every file lands under pytest's tmp.
"""
# ruff: noqa: F811  (imported fixtures are used by name)
from __future__ import annotations

import json
from pathlib import Path

import pytest

from agents.outputs import ReplyWithOutputs
from tests.test_26as_journal import _write_entities_yaml_26as
from tests.test_tds18_already_posted import _book
from tests.test_tds19_journal_year import _CallsTools, write_statement
from tests.test_tds_journal_fixes import m, read_csv
from tests.test_ui24_extra_outputs import _skill, dirs  # noqa: F401  (fixture)
from tests.test_ui54_run_history import hist  # noqa: F401  (fixture)
from ui.tabs import _generic

LINE = ("The run finished. There was nothing to put into a file, so no download is offered. "
        "The reason is below.")
OLD_ERROR = ("Error: the run did not finish successfully \u2014 no output file was produced, so there "
             "is nothing to download. Check the details below, fix the input, and run again.")
REPLY = "**Nothing to import**: everything is already there. No file was written."


def _drive(monkeypatch, dirs, run_fn, mode="direct"):
    import agents.registry as registry
    skill = _skill(extras=())
    skill.mode = mode
    monkeypatch.setattr(registry, "load_run_function", lambda s: run_fn)
    monkeypatch.setattr(_generic._config, "materialize_legacy_config", lambda active: {})
    monkeypatch.setattr(_generic._runlog, "new_log_path", lambda name: dirs.tmp / "run.log")
    monkeypatch.setattr(_generic._runlog, "write_run_log", lambda *a, **k: None)
    md, button, path_box = list(_generic._make_run_handler(skill)("ENT", "model"))[-1]
    return md, button, path_box


def _last_record(hist):
    return json.loads(hist.read_text(encoding="utf-8").splitlines()[-1])


def _returns(reply, content=None, seen=None):
    """A run function that answers `reply`; `content` (when given) is written to the main file."""
    def run(output_path="", **_kw):
        if seen is not None:
            seen.append(Path(output_path))
        if content is not None:
            Path(output_path).write_bytes(content)
        return reply
    return run


def _flagged(text=REPLY):
    return ReplyWithOutputs(text, (), withhold_primary=True, nothing_to_deliver=True)


def _assert_nothing_to_write(md, button, dirs):
    assert "### Nothing to write" in md and LINE in md
    assert "**Result:**" in md and "Full log:" in md
    for gone in ("Error", "fix the input", "did not finish", "Not ready to import",
                 "rag-error", "rag-warn", "### Done"):
        assert gone not in md, gone                                        # NEGATIVE
    assert not button.get("interactive") and not button.get("value")
    assert not list(dirs.stage.iterdir())                                  # no copy staged


def test_the_default_is_off():
    assert ReplyWithOutputs("t").nothing_to_deliver is False
    assert ReplyWithOutputs("t", (), True).nothing_to_deliver is False


@pytest.mark.parametrize("mode", ["direct", "agent"])
def test_no_file_on_purpose_is_not_an_error(monkeypatch, dirs, hist, mode):
    md, button, _ = _drive(monkeypatch, dirs, _returns(_flagged()), mode)
    _assert_nothing_to_write(md, button, dirs)
    assert md.index("### Nothing to write") < md.index("everything is already there")
    rec = _last_record(hist)
    assert rec["result"] == "ok" and rec["out"] == ""
    assert rec["why"] == "Nothing to import: everything is already there. No file was written."


def test_an_empty_file_left_there_is_neither_offered_nor_deleted(monkeypatch, dirs, hist):
    seen: list = []
    md, button, _ = _drive(monkeypatch, dirs, _returns(_flagged(), content=b"", seen=seen))
    _assert_nothing_to_write(md, button, dirs)
    assert seen[0].is_file() and seen[0].read_bytes() == b""
    rec = _last_record(hist)
    assert rec["result"] == "ok" and rec["out"] == ""                      # NEGATIVE: no file name


@pytest.mark.parametrize("reply", ["plain reply", ReplyWithOutputs("plain reply", ())])
def test_no_flag_and_no_file_is_still_the_error(monkeypatch, dirs, hist, reply):
    md, button, _ = _drive(monkeypatch, dirs, _returns(reply))
    assert OLD_ERROR in md and "Nothing to write" not in md
    assert not button.get("interactive")
    assert _last_record(hist)["result"] == "failed"


@pytest.mark.parametrize("text, result, why", [
    ("ERROR: the made-up book could not be read.", "failed", "could not be read"),
    ("Nothing to import - 1 made-up journal differs (RED FLAG above).", "attention", "RED FLAG"),
])
def test_what_the_reply_says_still_wins_in_the_history(monkeypatch, dirs, hist, text, result, why):
    _drive(monkeypatch, dirs, _returns(_flagged(text)))
    rec = _last_record(hist)
    assert rec["result"] == result and why in rec["why"]
    assert rec["result"] != "ok"                                           # NEGATIVE


def test_a_red_flag_reply_opens_with_the_attention_box(monkeypatch, dirs, hist):
    text = "RED FLAG: a made-up journal differs from the book.\nNothing to import. No file was written."
    md, button, _ = _drive(monkeypatch, dirs, _returns(_flagged(text)))
    assert "Needs your attention - 1 item(s) below need a decision" in md and "rag-warn" in md
    assert LINE in md and not button.get("interactive")
    assert "Nothing to write" not in md and "use the output" not in md      # NEGATIVE


def test_a_reply_that_reads_as_failed_keeps_todays_error(monkeypatch, dirs, hist):
    md, button, _ = _drive(monkeypatch, dirs, _returns(_flagged("ERROR: the made-up book could not be read.")))
    assert OLD_ERROR in md and not button.get("interactive")
    assert "Nothing to write" not in md and LINE not in md                  # NEGATIVE
    assert _last_record(hist)["result"] == "failed"


def test_withhold_alone_with_a_file_is_still_not_ready(monkeypatch, dirs, hist):
    reply = ReplyWithOutputs("fix a row first", (), withhold_primary=True)
    md, button, _ = _drive(monkeypatch, dirs, _returns(reply, content=b"a,b\n"))
    assert "### Not ready to import" in md and "Nothing to write" not in md
    assert not button.get("interactive")
    assert _last_record(hist)["result"] == "not_ready"


@pytest.mark.parametrize("mode", ["direct", "agent"])
def test_an_exception_is_still_failed(monkeypatch, dirs, hist, mode):
    def boom(**_kw):
        raise RuntimeError("made-up failure")
    md, _button, _ = _drive(monkeypatch, dirs, boom, mode)
    assert "Error: run failed: made-up failure" in md and "Nothing to write" not in md
    assert _last_record(hist)["result"] == "failed"


# ---- the 26AS journal -----------------------------------------------------------------------

Z1 = (1, "ZENITH BANK", "194A", 10000.0, 1000.0)
P1 = (3, "ACME CONSULTING LLP", "194T", 100000.0, 10000.0)
TDS_EXPENSE = "Expense:TDS on Partnership Payments"
KINDS = {
    "nothing to import": "**Nothing to import**",
    "no entries": "**Nothing to journal**: this statement",
    "only partner payments": "**Nothing to journal**: the only entries",
}


@pytest.fixture
def journal(tmp_path, monkeypatch):
    """journal(kind, output_path) -> the 26AS agent's own reply for a made-up statement."""
    from agents.skill_26as_journal import agent as AG
    from ui import _safe_paths
    monkeypatch.setattr(_safe_paths, "known_folders", lambda: [tmp_path.resolve()])
    monkeypatch.setattr(AG, "build_agent", lambda tools, prompt, cfg, model: _CallsTools(tools, True))
    monkeypatch.setattr(AG, "check_26as_owner", lambda *a, **k: ("ok", ""))
    state = {"reco": "MATCH"}
    monkeypatch.setattr(AG.T._BTJ, "reconcile_s194t", lambda *a, **k: m.S194TReco(
        applicable=True, status=state["reco"], message="made-up reconciliation"))

    def run(kind, output_path, reco=None):
        state["reco"] = reco or state["reco"]
        rows = {"no entries": [], "only partner payments": [P1]}.get(kind, [Z1])
        x = write_statement(tmp_path / "x.xlsx", {"Part I": rows, "Part II": [], "Part VI": []})
        book_txns = ()
        if kind == "nothing to import":             # every journal of Z1 is already in the book
            first = tmp_path / "first.csv"
            m.run(x, _book(tmp_path / "empty.gnucash"), first)
            by: dict = {}
            for r in read_csv(first):
                by.setdefault(r["Transaction ID"], []).append((r["Account"], float(r["Amount"])))
            book_txns = tuple(by.items())
        partner = kind == "only partner payments"
        entities = _write_entities_yaml_26as(
            tmp_path, key="syn-firm",
            partner_comp_accounts={"tds_expense": TDS_EXPENSE} if partner else None)
        return AG.run(xlsx_path=str(x), gnucash_path=str(_book(tmp_path / "b.gnucash", book_txns)),
                      output_path=str(output_path), entity="syn-firm", entities_path=str(entities))
    return run


@pytest.mark.parametrize("kind", sorted(KINDS))
def test_the_26as_journal_says_it_had_nothing_to_write(tmp_path, journal, kind):
    res = journal(kind, tmp_path / "out.csv")
    assert str(res).startswith(KINDS[kind])
    assert res.nothing_to_deliver is True and res.withhold_primary is True
    assert not (tmp_path / "out.csv").exists()


@pytest.mark.parametrize("kind", sorted(KINDS))
def test_the_26as_reply_on_the_screen_and_in_the_history(monkeypatch, dirs, hist, journal, kind):
    def run_fn(output_path="", **_kw):
        return journal(kind, output_path)
    md, button, _ = _drive(monkeypatch, dirs, run_fn, "agent")
    assert "### Nothing to write" in md and LINE in md
    assert "did not finish" not in md and "fix the input" not in md          # NEGATIVE
    assert not button.get("interactive")
    rec = _last_record(hist)
    assert rec["result"] == "ok" and rec["out"] == "" and rec["why"].startswith("Nothing to ")
    assert "**" not in rec["why"]


def test_an_open_partner_reconciliation_still_reads_attention(monkeypatch, dirs, hist, journal):
    def run_fn(output_path="", **_kw):
        return journal("only partner payments", output_path, reco="OPEN")
    md, _button, _ = _drive(monkeypatch, dirs, run_fn, "agent")
    assert "Needs your attention - 1 item(s) below need a decision" in md and LINE in md
    assert "### Nothing to write" not in md                                 # NEGATIVE
    rec = _last_record(hist)
    assert rec["result"] == "attention" and "s.194T reconciliation" in rec["why"]


def test_an_ordinary_statement_has_no_flag(tmp_path, journal):
    res = journal("ordinary", tmp_path / "out.csv")
    assert "**Journals built**" in str(res) and (tmp_path / "out.csv").is_file()
    assert getattr(res, "nothing_to_deliver", False) is False


@pytest.mark.parametrize("kind", ["ordinary", "no entries"])
def test_a_blocking_issue_keeps_not_ready(tmp_path, monkeypatch, journal, kind):
    from agents.skill_26as_journal import agent as AG
    monkeypatch.setattr(AG.T, "preflight_issues", lambda *a, **k: (["made-up issue"], ""))
    monkeypatch.setattr(AG.T._BTJ, "format_preflight", lambda issues: ["RED FLAG: made-up issue"])
    res = journal(kind, tmp_path / "out.csv")
    assert res.withhold_primary is True
    assert res.nothing_to_deliver is False                                  # NEGATIVE
