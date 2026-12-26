"""
tools.py — implementation helpers for the 26AS TDS Journal skill.

These are PLAIN functions (not LangChain tools). agent.py wraps them as
closures that capture the file paths, so the LLM never has to pass a path
(small local models garble long Windows paths) — it only decides account
choices. The deterministic builder always writes a valid, balanced CSV
(unmatched deductors go to Suspense), and every call verifies its own output.
"""
import ast
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPT = Path(__file__).parent / "scripts" / "build_tds_journals.py"

# build_tds_journals.py normally runs as a stand-alone subprocess (below), but
# final_summary() needs its read-only reconcile_s194t()/S194TReco directly
# (not scraped from subprocess stdout) so the reco appears in the single
# authoritative summary agent.py returns -- see final_summary's docstring.
# scripts/ is not a package (mirrors that module's own sys.path-insert
# comment for tds_learnings.py), so import it the same way.
from agents import safe_cells  # noqa: E402
from agents import _paths  # noqa: E402
_paths.ensure_scripts("skill_26as_journal")
import build_tds_journals as _BTJ  # noqa: E402
from agents.gnc_book import GncBookUnreadable, read_xml_root  # noqa: E402


def _today():
    """Today's date, in one place so tests can replace it. Used only for the
    "this year is not over" note in final_summary()."""
    import datetime
    return datetime.date.today()


def _dated_line(posted: dict) -> str:
    """"- Entries dated 31 Mar 2026 (FY 2025-26)" from the posted sidecar, or ""
    when an older sidecar has no date. When that day is still ahead, a note says
    the statement can still change."""
    import datetime
    fy = str(posted.get("fy") or "").strip()
    iso = str(posted.get("journal_date") or "").strip()
    if not fy or not iso:
        return ""
    try:
        d = datetime.date.fromisoformat(iso)
    except ValueError:
        return ""
    line = f"- Entries dated {d.day} {d.strftime('%b')} {d.year} (FY {fy})"
    if d > _today():
        line += ": this year is not over, so the statement can still change"
    return line


def _run_script(args: list[str]) -> str:
    result = subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        capture_output=True, text=True,
    )
    if result.returncode != 0:
        return f"ERROR: {result.stderr.strip() or result.stdout.strip()}"
    return result.stdout.strip() or "Done."


def _verify(csv_path: str) -> str:
    """Balance check: every transaction's signed Amount splits must sum to zero
    and no split may have a blank Account."""
    p = Path(csv_path)
    if not p.is_file():
        return f"NOTE: could not re-open {p.name} to verify (it was still saved)."
    groups: dict = {}
    order: list = []
    with p.open(newline="", encoding="utf-8") as f:
        for row in safe_cells.DictReader(f):
            acct = (row.get("Account") or "").strip()
            amt = float(row["Amount"]) if (row.get("Amount") or "").strip() else 0.0
            key = (row.get("Transaction ID") or "").strip() or (
                (row.get("Date") or "") + "|" + (row.get("Description") or ""))
            if key not in groups:
                groups[key] = [0.0, False]
                order.append(key)
            groups[key][0] += amt
            if not acct:
                groups[key][1] = True
    problems = []
    for key in order:
        total, blank = groups[key]
        if abs(total) >= 0.01:
            problems.append(f"{key}: does not balance (sum {total:.2f})")
        if blank:
            problems.append(f"{key}: a split has a blank Account")
    if problems:
        return "VERIFY PROBLEMS:\n" + "\n".join(problems)
    return f"VERIFIED — {len(order)} transactions, all balanced."


def _normalize_overrides(overrides) -> "dict | str":
    """Accept overrides as a dict (object), a JSON / python-dict string, or
    None, and return {str(sr): account_path}, or an error string. A missing /
    None / empty payload normalizes to {} — a no-op — because some tool-calling
    models invoke this with no arguments, which must degrade gracefully rather
    than hard-fail the run."""
    if overrides is None:
        return {}
    if isinstance(overrides, str):
        s = overrides.strip()
        if not s:
            return {}
        try:
            overrides = json.loads(s)
        except Exception:
            try:
                overrides = ast.literal_eval(s)
            except Exception:
                return ('ERROR: overrides must be an object like '
                        '{"2": "Income:Interest Income:Interest on HDFC - FD"}.')
    if not isinstance(overrides, dict):
        return 'ERROR: overrides must be an object {sr: account_path}.'
    # Keys are deductor Sr numbers. Tool-calling models frequently echo the
    # display label ("Sr 7") or pass an int; normalize each key to the bare
    # number so the builder can int() it, and drop any key with no number
    # (rather than let it crash the subprocess with int("Sr 7")).
    out: dict[str, str] = {}
    for k, v in overrides.items():
        if not v:
            continue
        # TDS-05: Sr numbers restart per Part, so a key may carry its series
        # ("15GJ2" = Part II Sr 2). Keep the series; a bare number stays bare
        # and means Part I, exactly as before.
        m = re.search(r"(TDSJ|15GJ|TCSJ)\D*(\d+)", str(k), re.I)
        if m:
            out[m.group(1).upper() + m.group(2)] = v
            continue
        m = re.search(r"\d+", str(k))
        if m:
            out[m.group(0)] = v
    return out


def _gate_ambiguous_overrides(overrides: dict, output_path: str):
    """LLM overrides for an Ambiguous row (two or more tied credit-account
    candidates) are accepted ONLY if the chosen account is one of that row's
    Tied Candidates. An override to any other account is REJECTED before the
    builder subprocess ever runs -- the row keeps its existing first-wins
    account and Needs Review flag, exactly as if no override had been
    supplied for it. This gate applies only to Ambiguous rows: Suspense and
    every other row pass through untouched, and the human Review tab
    (skill_26as_journal's Gradio review UI, `_apply_changes`) is a completely
    separate code path this gate does not reach -- a person can still assign
    an Ambiguous row to any account there.

    Returns (accepted_dict, []) when every requested override is either
    accepted or not subject to the gate (row missing / not Ambiguous), or a
    "REJECTED: ..." string naming each rejected Sr, its deductor and why, if
    at least one override is rejected -- in which case the whole call is
    short-circuited (no overrides are applied) so the caller can report the
    rejection before touching the subprocess or the output file.
    """
    out = Path(output_path)
    review = out.with_name(out.stem + "-review.csv")
    if not review.is_file():
        return overrides, []

    with review.open(newline="", encoding="utf-8") as f:
        # TDS-05: Sr restarts per Part, so rows are keyed series + Sr
        # ("TDSJ2", "15GJ2"), never by Sr alone.
        rows_by_sr = {}
        for r in safe_cells.DictReader(f):
            series = _BTJ.series_for_category((r.get("Category") or "").strip())
            rows_by_sr[series + (r.get("Sr") or "").strip()] = r

    accepted: dict[str, str] = {}
    rejections: list[str] = []
    for sr, account in overrides.items():
        bare = str(sr).isdigit()
        row = rows_by_sr.get(("TDSJ" + str(sr)) if bare else str(sr))
        label = f"Sr {sr}" if bare else str(sr)
        if row is None or (row.get("Confidence") or "").strip() != "Ambiguous":
            accepted[sr] = account
            continue
        tied = [t.strip() for t in (row.get("Tied Candidates") or "").split(";")
                if t.strip()]
        if account in tied:
            accepted[sr] = account
        else:
            deductor = (row.get("Deductor") or "?").strip()
            rejections.append(
                f"{label} ({deductor}): '{account}' is not one of the tied "
                f"candidates ({', '.join(tied) or 'none listed'}); the row "
                f"keeps its existing account and stays flagged for manual "
                f"review in the Review tab."
            )

    if rejections:
        return "REJECTED:\n" + "\n".join(rejections)
    return accepted, rejections


def run_build(xlsx_path: str, gnucash_path: str, output_path: str,
              partner_comp_configured: bool = False,
              tds_expense_account: str = "") -> str:
    """Deterministic build + self-verify. Returns the summary + verification."""
    args = [xlsx_path, gnucash_path, output_path]
    if partner_comp_configured:
        args.append("--partner-comp-configured")
    if tds_expense_account:
        args += ["--tds-expense-account", tds_expense_account]
    out = _run_script(args)
    if out.startswith("ERROR"):
        return out
    return out + "\n\n" + _verify(output_path)


def _existing_account_paths(gnucash_path: str):
    """Set of full account paths in the .gnucash book (without 'Root Account:').
    Raises GncBookUnreadable if the book can't be read. Used to compute
    accounts-to-create."""
    root = read_xml_root(gnucash_path)
    ns = {"act": "http://www.gnucash.org/XML/act"}
    by_id = {}
    for a in root.iter("{http://www.gnucash.org/XML/gnc}account"):
        nm = a.find("act:name", ns)
        idv = a.find("act:id", ns)
        if nm is None or idv is None:
            continue
        par = a.find("act:parent", ns)
        by_id[idv.text] = (nm.text, par.text if par is not None else None)

    def full(i):
        parts, cur, seen = [], i, set()
        while cur in by_id and cur not in seen:
            seen.add(cur)
            n, p = by_id[cur]
            parts.append(n)
            cur = p
        parts = list(reversed(parts))
        if parts and parts[0].lower().startswith("root"):
            parts = parts[1:]
        return ":".join(parts)

    return {full(i) for i in by_id}


def preflight_issues(output_path: str, gnucash_path: str) -> tuple:
    """TDS-15: -> (issues, error). `issues` = income accounts the journal (full
    file or its Part-I-only split) would leave on a DEBIT balance, computed
    from the book's own balances. `error` is non-empty when the check could not
    run (no/unreadable book); a caller must show that, never treat it as clean."""
    if not gnucash_path:
        return [], "no GnuCash book was given, so account balances could not be read"
    out = Path(output_path)
    if not out.is_file():
        return [], "the journal file was not found"
    return _BTJ.preflight_for_csv(out, Path(gnucash_path))


def posted_info(output_path: str) -> dict:
    """TDS-18: the already-posted check the build wrote next to the CSV, or {}
    when there is none (older run, unreadable file)."""
    try:
        side = _BTJ.posted_sidecar_path(Path(output_path))
        return json.loads(side.read_text(encoding="utf-8")) if side.is_file() else {}
    except Exception:  # noqa: BLE001
        return {}


def nothing_to_import(output_path: str) -> bool:
    return bool(posted_info(output_path).get("nothing_to_import"))


def no_entries(output_path: str) -> bool:
    """True when the build found no TDS, 15G/15H or TCS entry in the workbook."""
    return bool(posted_info(output_path).get("no_entries"))


def only_left_out(output_path: str) -> bool:
    """True when the statement's only entries are ones left out on purpose."""
    return bool(posted_info(output_path).get("only_left_out"))


def _reco_line(xlsx_path: str, gnucash_path: str, tds_expense_account: str) -> str:
    """The read-only s.194T reconciliation line, or "" when there is none."""
    if not (xlsx_path and tds_expense_account):
        return ""
    try:
        reco = _BTJ.reconcile_s194t(Path(xlsx_path), Path(gnucash_path),
                                    tds_expense_account)
    except Exception as e:
        reco = _BTJ.S194TReco(
            applicable=True, status="VARIANCE",
            message=f"could not complete the s.194T reconciliation: {e}",
        )
    if reco is None:
        return ""
    marker = "*** " if reco.loud else ""
    return (f"- {marker}s.194T reconciliation (26AS vs Partner "
            f"Comp journal): {reco.status} -- {reco.message}")


def final_summary(output_path: str, gnucash_path: str = "",
                  xlsx_path: str = "", tds_expense_account: str = "") -> str:
    """The single authoritative summary shown to the user, computed from the
    output CSV + review sidecar (NOT from the LLM's narration, which a small
    model gets wrong). Reports the matched total split into parser vs LLM,
    Suspense, and accounts to create.

    TDS-13: when xlsx_path and tds_expense_account are both given (i.e. this
    entity has partner_comp_accounts configured), also appends the read-only
    s.194T reconciliation result -- computed fresh here via
    build_tds_journals.reconcile_s194t() rather than scraped from the build
    subprocess's stdout, so this stays the single authoritative summary."""
    out = Path(output_path)
    review = out.with_name(out.stem + "-review.csv")
    lines = []
    # TDS-18: the already-posted check (written by the build next to the CSV).
    posted = posted_info(output_path)
    for m in posted.get("mismatched") or []:
        lines.append("**" + _BTJ.mismatch_red_flag(m) + "**")
    if posted.get("error"):
        lines.append("- NOT CHECKED - the already-posted check did not run: "
                     + posted["error"])
    if posted.get("nothing_to_import"):
        _txt = _BTJ.nothing_to_import_text(posted.get("already_posted") or [],
                                           posted.get("mismatched") or [])
        lines.append(_txt.replace("Nothing to import", "**Nothing to import**", 1)
                     + " No CSV was written.")
        return chr(10).join(lines)
    if posted.get("possibly_posted"):
        lines.append("- " + _BTJ.lookalike_text(posted["possibly_posted"]))
    if posted.get("already_posted"):
        lines.append("- ALREADY POSTED (left out of the import file): "
                     + ", ".join(posted["already_posted"]))
    if posted.get("no_entries"):
        # TDS-19: a workbook with no entry in Part I, II or VI. Nothing was
        # built, and that must read as such: a nil statement and a conversion
        # that caught nothing both show here.
        lines.append(
            f"**Nothing to journal**: this statement (FY {posted.get('fy') or '?'}) "
            "has no TDS, 15G/15H or TCS entries. No CSV was written. If the PDF "
            "does show entries, run 26AS Convert again and check the workbook.")
        reco_line = _reco_line(xlsx_path, gnucash_path, tds_expense_account)
        if reco_line:
            lines.append(reco_line)
        return "\n".join(lines)
    if posted.get("only_left_out"):
        lines.append(
            "**Nothing to journal**: the only entries in this statement "
            f"(FY {posted.get('fy') or '?'}) are partner payments (s.194T), which "
            "the Partner Comp journal books. No CSV was written.")
        reco_line = _reco_line(xlsx_path, gnucash_path, tds_expense_account)
        if reco_line:
            lines.append(reco_line)
        return "\n".join(lines)
    # TDS-15: RED FLAGs go at the very TOP, before any count.
    pf_issues, pf_error = preflight_issues(output_path, gnucash_path)
    for rf in _BTJ.format_preflight(pf_issues):
        lines.append("**" + rf + "**")
    if pf_error:
        lines.append("- NOT CHECKED - income-account balance pre-flight did not run: "
                     + pf_error)
    lines.append("**Journals built**")
    dated = _dated_line(posted)
    if dated:
        lines.append(dated)

    if review.is_file():
        with review.open(newline="", encoding="utf-8") as f:
            rows = list(safe_cells.DictReader(f))
        if rows:
            def conf(r):
                return (r.get("Confidence") or "").strip()
            parser = [r for r in rows if conf(r) in ("High", "Medium")]
            llm = [r for r in rows if conf(r) == "Override"]
            ambiguous = [r for r in rows if conf(r) == "Ambiguous"]
            suspense = [r for r in rows if conf(r) == "Suspense"
                        or "Suspense" in (r.get("Credit Account") or "")]
            # Rows left out on purpose are not in the file: counted by
            # themselves, never as matched or on Suspense.
            left_out = [r for r in rows if (r.get("Basis") or "").startswith(
                _BTJ.PARTNER_COMP_BASIS)]
            if left_out:
                rows = [r for r in rows if r not in left_out]
                parser = [r for r in parser if r not in left_out]
                llm = [r for r in llm if r not in left_out]
                ambiguous = [r for r in ambiguous if r not in left_out]
                suspense = [r for r in suspense if r not in left_out]
            n = len(rows)
            lines.append(
                f"- Matched: {len(parser) + len(llm)} of {n} "
                f"({len(parser)} by the parser, {len(llm)} resolved by the LLM)"
            )
            if ambiguous:
                # Ambiguous rows already have a real (first-wins) credit
                # account posted — they are not Suspense and the LLM must
                # not try to resolve them (two or more candidates tied on
                # score); only the user, in the Review tab, can pick the
                # right one from "Tied Candidates".
                amb_line = (f"- Ambiguous (tied candidates — tag manually in "
                            f"the Review tab, not for the LLM): {len(ambiguous)}")
                amb_line += " — " + ", ".join(
                    (r.get("Deductor") or "?").strip() for r in ambiguous)
                lines.append(amb_line)
            susp_line = f"- On Suspense (need manual review): {len(suspense)}"
            if suspense:
                susp_line += " — " + ", ".join(
                    (r.get("Deductor") or "?").strip() for r in suspense)
            lines.append(susp_line)
            if left_out:
                one = len(left_out) == 1
                lines.append(
                    f"- Left out on purpose: {len(left_out)} partner payment"
                    f"{'' if one else 's'} (s.194T). The Partner Comp journal "
                    f"books {'it' if one else 'them'}.")
            # TDS-04: a leg refused because its account is a placeholder/hidden
            # one. Loud, because the import would otherwise look complete.
            blocked_rows = [r for r in rows if "BLOCKED ACCOUNT" in (r.get("Basis") or "")]
            if blocked_rows:
                lines.append(
                    "- *** NOT POSTED to a placeholder/hidden account (that leg is on "
                    "Suspense; create or unhide a postable account): "
                    + ", ".join((r.get("Deductor") or "?").strip() for r in blocked_rows))

    existing = None
    if gnucash_path:
        try:
            existing = _existing_account_paths(gnucash_path)
        except GncBookUnreadable as exc:
            lines.append(f"- Accounts to create in GnuCash: NOT CHECKED, {exc}")
    if existing is not None and out.is_file():
        with out.open(newline="", encoding="utf-8") as f:
            used = {(r.get("Account") or "").strip() for r in safe_cells.DictReader(f)}
        missing = sorted(a for a in used if a and a not in existing)
        lines.append("- Accounts to create in GnuCash before import: "
                     + (", ".join(missing) if missing else "none"))

    reco_line = _reco_line(xlsx_path, gnucash_path, tds_expense_account)
    if reco_line:
        lines.append(reco_line)

    return "\n".join(lines)


def run_apply(xlsx_path: str, gnucash_path: str, output_path: str,
              overrides, partner_comp_configured: bool = False,
              tds_expense_account: str = "") -> str:
    """Re-build applying credit-account overrides, then self-verify."""
    norm = _normalize_overrides(overrides)
    if isinstance(norm, str):       # error message
        return norm
    if not norm:
        return "No overrides supplied; the existing CSV is unchanged and valid."
    gated = _gate_ambiguous_overrides(norm, output_path)
    if isinstance(gated, str):      # one or more overrides rejected
        return gated
    norm, _rejections = gated
    if not norm:
        return "No overrides supplied; the existing CSV is unchanged and valid."
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False,
                                     encoding="utf-8") as f:
        json.dump(norm, f)
        ov_path = f.name
    args = [xlsx_path, gnucash_path, output_path, ov_path]
    if partner_comp_configured:
        args.append("--partner-comp-configured")
    if tds_expense_account:
        args += ["--tds-expense-account", tds_expense_account]
    try:
        out = _run_script(args)
        if out.startswith("ERROR"):
            return out
        return out + "\n\n" + _verify(output_path)
    finally:
        # BNK-14: the overrides file is this run's own temp file; remove it
        # when the run ends. A failure to remove never hides the result.
        try:
            os.remove(ov_path)
        except OSError:
            pass
