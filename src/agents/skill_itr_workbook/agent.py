"""
agent.py -- ITR Workbook -- DIRECT mode, no LLM in the deterministic core.

Batch 1 of 7: builds the account tree (since ITR-31 from the GnuCash book) and
runs the built-in identity checks (pattern: skill_26as/agent.py).
Batch 2 of 7: the book is cross-checked against the year's own activity
(plan section 1.2, point 4; since ITR-31 the "Year totals check").
Batch 3 of 7: when the optional mapping_file is supplied, resolves every
account leaf to a tag (scripts/mapping.py, nearest-ancestor). Any unmapped
leaf blocks the run (status BLOCKED-FOR-REVIEW, plan section 4.1
fail-loud + learning loop): an LLM tag suggestion is attempted for each
(scripts/suggest.py, degrades to no-suggestion with no endpoint
configured) and a <output>-proposed-mappings.yaml snippet is written next
to the output file, ready to review and paste into the mapping file. No
value from an unmapped leaf reaches any downstream schedule.
Batch 4 of 7: when the optional form16_pdf is supplied, parses the TRACES
Part B/Annexure-I salary computation (scripts/parse_form16.py) and prints
the employer TAN, the 115BAC(1A) opt-out election, and the form's own
internal consistency checks (flagged, never "corrected"). When a
mapping_file is ALSO supplied, additionally runs the two Book<->Form16
cross-checks (scripts/verify.py: 17(1) vs SALARY_GROSS, net tax payable
vs TAXPAID_TDS_SALARY). form16_pan is the decryption password for an
encrypted certificate (TRACES convention: password == employee PAN) --
never stored, used only for this one parse call.
Batch 6 of 7: when mapping_file resolves every leaf (STATUS OK), builds the
full schedule model (scripts/schedules.py, fed by scripts/rules.py's
tax-rules config for the picked FY) and writes the
standardized, formula-driven ITR workbook (scripts/write_workbook.py) --
14 sheets, Computation cells all `='<sheet>'!<cell>` formulas, a
both-regimes tax-block comparison keyed off the Entity sheet's regime
cell. CG-lot reconstruction (scripts/lots.py) + FMV/scrips lookup feed
CapitalGains; dividend/interest quarter bucketing (scripts/quarters.py)
feeds OtherSources, driven by 26AS transaction dates when an as26_workbook
is supplied (CF5, scripts/as26.py), else by book posting dates.
entities_path/entity_key/rules_dir/scrips_path are keyword-only run()
params for this engine; entity_key defaults to the mapping_file's stem.
Falls back to the Batch-1-style stub workbook whenever mapping is
absent/blocked or no rules config matches the FY.
Batch 7 of 7 (final): entity/ay/regime dropdowns land in skill.yaml
(options_from: itr_entities / itr_ay_years; entity_key/ay/regime_override
run() params). The entity is now resolved up front, so an encrypted
Form 16's decrypt password auto-derives from the resolved entity's PAN
(form16_pan removed as a UI input, still available as a programmatic
override). The picked `ay` is the filing year (since ITR-31 it is required and the
book is read for exactly that year).
Batch 8: entities_path/rules_dir/scrips_path are now anchored (by the UI's
`{data_root}` run_args token, see ui/tabs/_generic.py) to the same data root
ui/_config.data_root_dir() resolves in both source and frozen builds, fixing
a frozen-build bug where the CWD-relative defaults doubled up as
Data/Data/itr/... _resolve_entity() now fails loud (EntityResolutionError)
when an explicitly selected entity_key can't be resolved, instead of
silently substituting a generic UNKNOWN profile. A blank mapping_file with
a selected entity now auto-derives that entity's
<data_root>/itr/mappings/<entity>.mapping.yaml when it exists; true cold
start (no mapping anywhere) now routes into the same BLOCKED-FOR-REVIEW +
proposed-mappings-snippet flow as a partially mapped file, rather than
silently reporting STATUS: OK on an empty one-sheet stub.
2026-07-16 ITR Best-Effort Workbook, Part 1: BLOCKED-FOR-REVIEW-with-nothing-
built is gone. Any unmapped leaf (partial mapping OR true cold start) now
still builds the full BS + P&L + IT working workbook -- every unmapped leaf
routes into scripts/schedules.py's UNCLASSIFIED/REVIEW bucket
(build_unclassified) instead of silently being dropped, so BS/P&L totals
still tally with those amounts included. The IT working shows a DRAFT tax
(resolved items only) plus a worst-case upper bound (every unclassified
INCOME-type leaf taxed at the top slab; unclassified expense/deduction
items are never assumed to reduce tax) -- both loudly labelled, neither
presented as filing-ready. STATUS is now "BUILT -- N REVIEW ITEM(S)" (N>0)
instead of BLOCKED-FOR-REVIEW; the <output>-proposed-mappings.yaml
learning-loop snippet is still written whenever N>0. Hard-error paths
(unreadable book, unresolved entity, no entries in the year, mapping
VALIDATION ERROR) are unchanged -- still stub + ERROR, no workbook.

ITR-31: the balance-sheet HTML export is gone. The account tree is worked out
from the entity's GnuCash book for the picked Year, read up to 31 March of that
year (scripts/book_tree.py, the reader the Advance Tax screen uses). The year
comes from the Year dropdown alone; a book with no entries in the year, a
blank Year, or no book for the entity and year each stop the run (stub + ERROR).
The old HTML-only checks became book checks: the export's own date -> the year's
coverage of the book, the export's Imbalance row -> the book's Imbalance / Orphan
accounts, the truncated-file rule -> a WARNING when the last entry in the year
is a month or more before the year end, and the book<->HTML cross-check -> each
income/expense balance against the year's own activity.
"""
from __future__ import annotations

import argparse
import datetime
import re
import sys
from pathlib import Path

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
from agents import _paths, fin_year  # noqa: E402
_paths.ensure_scripts("skill_itr_workbook")
from parse_eguile import verify  # noqa: E402
import book_tree  # noqa: E402
import later_book as later_book_mod  # noqa: E402
import parse_gnucash as pg  # noqa: E402
import parse_form16  # noqa: E402
import verify as book_verify  # noqa: E402
import configs  # noqa: E402
import mapping as mapping_engine  # noqa: E402
import suggest  # noqa: E402
import rules as rules_engine  # noqa: E402
import schedules as sch  # noqa: E402
import write_workbook  # noqa: E402
import interest_234  # noqa: E402
import presentation  # noqa: E402
import as26 as as26_engine  # noqa: E402
import parse_foreign as foreign_engine  # noqa: E402
import foreign_dividend_journal as fdj  # noqa: E402
import run_accounts  # noqa: E402
import foreign_tax as foreign_tax_engine  # noqa: E402
from openpyxl.utils.exceptions import InvalidFileException  # noqa: E402

OK = "OK"
BLOCKED_FOR_REVIEW = "BLOCKED-FOR-REVIEW"   # hard-error paths only (bad book, unresolved
                                             # entity, AY mismatch, mapping VALIDATION ERROR) --
                                             # unmapped leaves no longer route here (2026-07-16
                                             # Part 1: best-effort build-with-call-outs instead).
BUILT_WITH_REVIEW_PREFIX = "BUILT --"
CANCELLED = "CANCELLED"   # user pressed Stop mid-run: no workbook is built (ITR-01)


def _fmt_date(d: datetime.date) -> str:
    return f"{d.day} {d:%b %Y}"


def _check_year_key(year_key: str | None) -> str | None:
    """None when ``year_key`` is a usable income-year key ('2024-25'), else a plain reason."""
    if not year_key:
        return "no Year was picked"
    m = re.fullmatch(r"(\d{4})-(\d{2})", year_key)
    if not m or (int(m.group(1)) + 1) % 100 != int(m.group(2)):
        return f"the Year {year_key!r} is not a financial year like 2024-25"
    return None


def _fy_to_ay(fy_year_key: str) -> str:
    """Convert a canonical income-year (FY) key, e.g. '2024-25', to the
    Assessment Year key format used by entities.yaml's regime_by_ay,
    e.g. '2025-26'."""
    start = int(fy_year_key[:4])
    return f"{start + 1}-{str(start + 2)[-2:]}"


def _provenance_summary_lines(tree, resolved: dict, mapping_entries: dict | None) -> list[str]:
    """Fail-loud (2026-07-19 mapping-precedence prompt item 1b): report the
    heuristic-vs-approved split in the run's own text summary, not only on
    the Mapping Review sheet -- and surface any heuristic-tagged INCOME
    account by name, since an unverified guess there can silently misstate
    taxable income. Returns [] when nothing has resolved yet (cold start)."""
    if not resolved:
        return []
    counts = write_workbook.provenance_counts(resolved, mapping_entries)
    lines = [
        f"Mapping: tag provenance -- {counts.get('approved', 0)} approved, "
        f"{counts.get('heuristic', 0)} heuristic (unverified), {counts.get('llm', 0)} llm-suggested, "
        f"{counts.get('inherited', 0)} inherited (of {len(resolved)} resolved leaf(ves))."
    ]
    income_leaves = write_workbook.heuristic_income_leaves(tree, resolved, mapping_entries)
    if income_leaves:
        lines.append(
            f"  WARNING: {len(income_leaves)} INCOME account(s) resolved via an unreviewed "
            "heuristic guess (not human-approved) -- verify before filing:"
        )
        for path, tag, amount in income_leaves:
            lines.append(f"    - {path} -> {tag} (FY total {amount})")
    return lines


def snippet_file_name(output_path: str, entity_key: str | None) -> str:
    """ITR-04: the proposed-mappings snippet carries the entity it was
    written for in its NAME (as well as inside the file). A run with no known
    entity keeps the plain legacy name."""
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", entity_key or "")
    infix = f"-{safe}" if safe else ""
    return f"{output_path}{infix}-proposed-mappings.yaml"


RED_FLAG_PREFIX = "RED FLAG:"


def _mapping_summary(
    tree,
    mapping_file: str | None,
    output_path: str,
    config_path: str,
    model_override: str | None,
    entity_key: str | None = None,
):
    """Resolve every book account leaf to a tag via the supplied mapping file (plan
    sections 3.1, 4.1). Returns (summary_lines, status, result_or_None).
    When mapping_file is blank (cold start -- no mapping supplied and none
    could be auto-derived for the entity), resolution still runs against an
    empty mapping so every leaf is treated as unmapped: this routes into the
    same BLOCKED-FOR-REVIEW + proposed-mappings snippet flow as a partially
    mapped file, rather than silently reporting OK with nothing built (a
    mapping-less run must never green-light an empty stub). status is OK
    only when every leaf actually resolved to a tag; BLOCKED-FOR-REVIEW
    whenever any leaf is unmapped -- in which case an LLM suggestion is
    attempted for each (degrades gracefully with no endpoint) and a
    <output>-proposed-mappings.yaml snippet is written next to output_path,
    ready to review and paste into the mapping file.
    result_or_None is the ResolutionResult (needed for the Form16
    cross-checks) when resolution ran at all, else None. loaded_entries is
    the raw guid -> MappingEntry dict (Mapping Review sheet's Suggested-by
    column needs the note/suggested_by_llm fields that ResolvedLeaf doesn't
    carry), or None when mapping_file is invalid. The 5th element is a list
    of HEADLINE lines (ITR-01) that the caller puts at the very top of the
    summary: an empty mapping, a stopped AI pass, a user Stop."""
    headline: list[str] = []
    known_paths = {n.guid: n.path for n in tree.all_nodes() if n.guid}
    cold_start = not mapping_file
    if cold_start:
        loaded = configs.MappingLoadResult(entries={}, warnings=[])
    else:
        try:
            loaded = configs.load_mapping(mapping_file, known_paths=known_paths)
        except configs.MappingValidationError as e:
            return [f"Mapping: VALIDATION ERROR: {e}"], BLOCKED_FOR_REVIEW, None, None, headline

    result = mapping_engine.resolve_tree(tree, loaded)
    held = [leaf for leaf in result.unmapped if leaf.held]
    if held:
        # ITR-07: accounts put on HOLD on purpose are named at the TOP of the
        # run. A held account is unmapped: it feeds no schedule and the
        # workbook is not filing-ready while any remain.
        headline.append(
            f"HELD: {len(held)} account(s) are on HOLD and feed NO schedule -- the workbook is NOT "
            "filing-ready until each gets a real tag: "
            + "; ".join(f"{leaf.path} ({leaf.reason})" for leaf in held)
        )
    if not result.resolved:
        headline.append(
            f"{presentation.EMPTY_MAPPING_ERROR_MARKER}: the mapping resolved 0 of "
            f"{len(result.unmapped)} account(s). Nothing is classified -- do not file this workbook. "
            "Assign tags in GnuCash > ITR > ITR Mapping, then run again."
        )
    lines = [f"Mapping: {len(result.resolved)} leaf(ves) resolved, {len(result.unmapped)} unmapped."]
    for w in result.warnings:
        lines.append(f"  WARNING: {w}")
    lines.extend(_provenance_summary_lines(tree, result.resolved, loaded.entries))

    if not result.blocked:
        lines.append("Mapping: OK -- every leaf resolved to a tag.")
        return lines, OK, result, loaded.entries, headline

    if cold_start:
        lines.insert(
            0,
            "Mapping: no mapping_file supplied and none found for this entity -- "
            "cold start: treating every leaf as unmapped.",
        )
    n_unmapped = len(result.unmapped)
    unmapped_total = sum(leaf.total or 0.0 for leaf in result.unmapped)
    status = f"{BUILT_WITH_REVIEW_PREFIX} {n_unmapped} REVIEW ITEM(S)"
    lines.append(
        f"Mapping: {n_unmapped} unmapped account(s) (Rs {unmapped_total:,.2f} total) -- routed to the "
        "UNCLASSIFIED/REVIEW bucket; the workbook still builds (best-effort, plan decision locked "
        "2026-07-16). See the Unclassified/Computation sheets for the DRAFT tax and worst-case "
        "upper bound. Unmapped accounts:"
    )
    for leaf in result.unmapped:
        mark = f" [HELD: {leaf.reason}]" if leaf.held else ""
        lines.append(f"  - {leaf.path} (FY total {leaf.total}){mark}")

    suggest._emit("Mapping resolved. Starting AI tag suggestions for unmapped accounts.")
    # A held account is never sent to the AI: someone chose to hold it.
    sug_run = suggest.run_suggestions(
        [leaf for leaf in result.unmapped if not leaf.held], result.resolved, config_path, model_override)
    suggestions = sug_run.suggestions
    if sug_run.cancelled:
        headline.insert(
            0,
            "ERROR: the run was stopped by the user during the AI tag suggestions -- "
            "NO workbook was built. Run again to get one.",
        )
        return lines, CANCELLED, result, loaded.entries, headline
    snippet = mapping_engine.proposed_mapping_snippet(result, suggestions, entity_key=entity_key)
    snippet_path = snippet_file_name(output_path, entity_key)
    Path(snippet_path).write_text(snippet, encoding="utf-8")
    lines.append(f"Proposed mappings written to {snippet_path} -- review and paste into the mapping file.")
    if sug_run.stopped_reason:
        headline.append(
            f"WARNING: AI tag suggestions stopped after {sug_run.attempted} call(s): "
            f"{sug_run.stopped_reason}. {sug_run.left_without} of {sug_run.total} unmapped "
            "account(s) have no AI suggestion."
        )
    if suggestions:
        lines.append(f"  ({len(suggestions)} of {n_unmapped} unmapped account(s) got an LLM suggestion.)")
    elif sug_run.stopped_reason:
        lines.append("  (No LLM suggestions -- the AI pass stopped, see the warning at the top.)")
    else:
        lines.append("  (No LLM suggestions -- no endpoint configured, or the replies could not be used.)")

    return lines, status, result, loaded.entries, headline


def _form16_summary(tree, data, parse_error: str | None, resolved: dict | None) -> list[str]:
    """Print the employer TAN, the 115BAC(1A) opt-out election, and the
    form's own internal consistency checks (flagged, never "corrected") for
    an already-parsed Form16Data. When `resolved` (the mapping engine's
    guid -> ResolvedLeaf) is available, also runs the two Book<->Form16
    cross-checks."""
    if parse_error is not None:
        return [f"Form16: PARSE ERROR: {parse_error}"]
    if data is None:
        return ["Form16: no form16_pdf supplied -- skipped."]

    lines = [
        f"Form16: employer TAN {data.tan}, certificate {data.certificate_no}, AY {data.assessment_year}.",
        f"Form16: opted out of 115BAC(1A)? {data.opted_out_115bac}",
    ]
    if data.regime is not None:
        lines.append(f"Form16: regime per 115BAC(1A) election = {data.regime}.")
    else:
        lines.append(f"Form16: regime NOT determinable ({data.regime_unparsed_reason}).")
    if data.extra_certificates:
        lines.append(f"Form16: {len(data.extra_certificates)} extra certificate(s) in this PDF:")
        for c in data.extra_certificates:
            if c.parsed:
                lines.append(
                    f"  {c.certificate_no or '?'}/{c.tan}: gross salary 1(d)={c.gross_salary_1d:.2f}, "
                    f"net tax payable (21)={c.tds_net_tax_payable_21:.2f}"
                )
            else:
                lines.append(f"  UNPARSED {c.certificate_no or '?'}/{c.tan}: {c.unparsed_reason}")
        if data.aggregate_gross_salary is not None:
            lines.append(
                f"Form16: aggregate gross salary (all parsed certificates) = "
                f"{data.aggregate_gross_salary:.2f}, aggregate salary TDS = {data.aggregate_salary_tds:.2f}"
            )
        if data.unparsed_certificates:
            lines.append(
                f"Form16: WARNING -- {len(data.unparsed_certificates)} certificate(s) could not be parsed "
                "and are EXCLUDED from the aggregate totals above; the true multi-employer total may be "
                "understated."
            )

    if data.identity_ok:
        lines.append(f"Form16: internal consistency OK ({len(data.identity_checks)} check(s)).")
    else:
        lines.append("Form16: internal consistency FAILURES (flagged, not corrected):")
        for c in data.identity_checks:
            if not c.ok:
                lines.append(f"  MISMATCH {c.label}: expected={c.expected:.2f} actual={c.actual:.2f}")

    if resolved is not None:
        form16_results = book_verify.cross_check_form16(tree, resolved, data)
        lines.append(book_verify.summarize_form16(form16_results))
    else:
        lines.append("Book<->Form16 cross-check: no mapping_file supplied -- skipped.")

    return lines


LATE_LAST_ENTRY_DAYS = 31   # a last entry this many days or more before year end draws a coverage WARNING


_MAX_DATES_NAMED = 5


def _closing_on_another_day_line(n: int, days: list, year_key: str) -> str:
    """AUD-25: the red flag for closing entries dated inside the year but not on its last day."""
    start, end = pg.fy_window(year_key)
    named = ", ".join(_fmt_date(d) for d in days[:_MAX_DATES_NAMED])
    if len(days) > _MAX_DATES_NAMED:
        named += f" and {len(days) - _MAX_DATES_NAMED} more"
    one = n == 1
    last = _fmt_date(end)
    return (
        f"{RED_FLAG_PREFIX} {n} year-end closing entr{'y is' if one else 'ies are'} dated {named} and not "
        f"{last}. {'It was' if one else 'They were'} KEPT, because only the closing entry of {last} is left "
        "out, so income, expense and tax paid may read too low or zero. In GnuCash, set the entry's date to "
        f"{last}, or undo the close; an entry that closes the year before belongs on "
        f"{_fmt_date(start - datetime.timedelta(days=1))}. Then build again."
    )


def _verify_summary(
    book_path: str,
    year_key: str,
    book_source: str,
    mapping_file: str | None,
    form16_pdf: str | None,
    form16_pan: str | None,
    output_path: str,
    config_path: str,
    model_override: str | None,
    entity_key: str | None = None,
):
    """Returns (summary_text, tree, book, failures, year_check_results,
    resolution_result_or_None, form16_data_or_None, year_key_or_None,
    status, mapping_entries_or_None). `tree`/`failures` are None-safe
    placeholders when the book could not be used (summary_text starts
    with 'ERROR:').

    ITR-31: the account tree is worked out from the entity's GnuCash book (``book_path``) up to 31 March
    of ``year_key``, with the same reader the Advance Tax screen uses (scripts/book_tree.py). Nothing is
    written to the book."""
    start, end = pg.fy_window(year_key)
    try:
        book, closing = pg.parse_book_and_closing(book_path)
    except Exception as e:  # noqa: BLE001 -- any unreadable book is one loud error, never a traceback
        return (f"ERROR: the GnuCash book {Path(book_path).name} could not be read ({type(e).__name__}). "
                "Nothing was built. Check the file is a GnuCash book that is not open elsewhere.",
                None, None, [], [], None, None, None, BLOCKED_FOR_REVIEW, None)

    # ITR-31: GnuCash's own close (Close Book) on this year's 31 March moves income and expense into
    # capital. Leave exactly those marked entries out so the year reads as it stood before the close.
    book, n_closing = book_tree.without_closing(book, closing, end)
    n_unmarked = book_tree.unmarked_closing_shaped(book, closing, end)
    n_other, other_days = book_tree.closing_on_other_days(book, closing, year_key)
    n_year, latest = book_tree.year_coverage(book, year_key)
    if n_year == 0:
        return (f"ERROR: the book {Path(book_path).name} has no entries dated in FY {year_key} "
                f"({_fmt_date(start)} to {_fmt_date(end)}), so there is nothing to build the workbook from. "
                "Nothing was built. Check that the book registered for this entity and year is the right "
                "file (Entities screen), or pick the right Year.",
                None, None, [], [], None, None, None, BLOCKED_FOR_REVIEW, None)

    tree = book_tree.tree_from_book(book, end)
    failures = verify(tree)
    for path, amount in book_tree.imbalance_accounts(tree):
        failures.append(f"{path} holds {amount:.2f}; GnuCash puts postings with no proper account there, "
                        "expected 0.00")
    if n_other:
        # AUD-25: also listed on the Reconciliation sheet; run() puts it at the top of the result.
        failures.append(_closing_on_another_day_line(n_other, other_days, year_key))
    node_count = sum(1 for _ in tree.all_nodes())
    lines = [
        f"Book: {Path(book_path).name} ({book_source}), read up to {_fmt_date(end)} for FY {year_key}.",
        f"Book coverage: {n_year} entr{'y' if n_year == 1 else 'ies'} dated in the year, the latest on {_fmt_date(latest)}.",
    ]
    if n_closing:
        lines.append(
            f"Closing entries: {n_closing} year-end closing entr{'y' if n_closing == 1 else 'ies'} "
            f"dated {_fmt_date(end)} (GnuCash Close Book) left out, so income and expense read as they "
            "stood before the close."
        )
    if n_unmarked:
        lines.append(
            f"WARNING: {n_unmarked} entr{'y' if n_unmarked == 1 else 'ies'} dated {_fmt_date(end)} look "
            "like a manual year-end close (an income or expense account against capital) but carry no "
            "GnuCash closing mark, so they were KEPT. If this is a manual close, income and tax paid may read low."
        )
    if (end - latest).days >= LATE_LAST_ENTRY_DAYS:
        lines.append(
            f"WARNING: the latest entry in the year is {(end - latest).days} days before the year end "
            f"({_fmt_date(end)}). If the book was copied or saved early, later entries are missing -- "
            "check before filing."
        )
    lines += [
        f"Read {node_count} account rows from the book.",
        f"Imbalance Amount: {tree.imbalance:.2f}",
        f"Total Assets Accounts: {tree.section_totals.get('Assets Accounts', 0.0):.2f}",
        f"Total Equity, Trading, and Liabilities: "
        f"{tree.section_totals.get('Equity, Trading, and Liabilities', 0.0):.2f}",
        f"Total Retained Earnings: {tree.section_totals.get('Retained Earnings', 0.0):.2f}",
    ]
    if failures:
        lines.append("Verify: VALIDATION ERRORS:")
        lines.extend(f"  - {f}" for f in failures)
    else:
        lines.append("Verify: OK -- all identity checks passed.")

    lines.append("")
    year_check = book_verify.cross_check(tree, book, year_key)
    lines.append(f"[FY {year_key}] {book_verify.summarize(year_check)}")

    lines.append("")
    mapping_lines, status, result, mapping_entries, headline = _mapping_summary(
        tree, mapping_file, output_path, config_path, model_override, entity_key,
    )
    # ITR-14: the accounts this run needed, written on EVERY run (a fully mapped
    # one too) so Review Mapping lists exactly these and nothing else.
    if status != CANCELLED:
        run_accounts.write(result, output_path, entity_key, year_key)
    lines.append(f"STATUS: {status}")
    lines.extend(mapping_lines)

    lines.append("")
    # The Book<->Form16 cross-check needs tags from an ACTUAL mapping file;
    # a cold-start ResolutionResult (mapping_file blank, resolved against an
    # empty mapping) is not one -- pass None so it reports "skipped" rather
    # than a spurious 0-vs-Form16 MISMATCH for every tag nothing was ever
    # supplied to resolve.
    resolved = result.resolved if (result is not None and mapping_file) else None
    form16_data = None
    form16_error = None
    if form16_pdf:
        try:
            form16_data = parse_form16.parse_form16(form16_pdf, pan=form16_pan)
        except parse_form16.Form16ParseError as e:
            form16_error = str(e)
    lines.extend(_form16_summary(tree, form16_data, form16_error, resolved))

    if headline:
        lines = headline + [""] + lines
    return "\n".join(lines), tree, book, failures, year_check, result, form16_data, year_key, status, mapping_entries


def _write_stub_workbook(output_path: str, summary: str) -> None:
    from openpyxl import Workbook
    from agents import safe_cells  # noqa: PLC0415
    wb = Workbook()
    ws = wb.active
    ws.title = "Reconciliation"
    ws["A1"] = "ITR Workbook -- scaffold (mapping/rules unavailable this run)"
    for i, line in enumerate(summary.splitlines(), start=2):
        ws.cell(row=i, column=1, value=line)
    safe_cells.save_text_workbook(wb, output_path)


class EntityResolutionError(Exception):
    """Raised by _resolve_entity when an explicitly selected entity_key
    cannot be resolved (entities.yaml missing/unreadable, or the key isn't
    in it). Fail-loud: a missing entity must never silently degrade to a
    generic Individual/new-regime profile, since that would silently pick
    the wrong regime/age band for the whole run."""


def _resolve_entity(mapping_file: str | None, entities_path: str, entity_key: str | None) -> configs.EntityProfile:
    """Resolve the entity profile driving rules.py/schedules.py's regime and
    age-class decisions (and, since Batch 7, the Form16 decrypt PAN).

    entity_key is normally the skill.yaml `entity` dropdown's value -- an
    explicit user selection. When it is set but cannot be resolved (the
    entities.yaml at entities_path is missing/unreadable, or the key isn't
    in it), this is fail-loud: EntityResolutionError is raised naming the
    resolved path that was looked at, rather than silently substituting a
    generic UNKNOWN/Individual/new-regime profile (which would silently
    pick the wrong regime/age band for the run).

    When entity_key is omitted, it defaults to the mapping file's stem
    (Data/itr/mappings/<entity>.mapping.yaml convention) as a best-effort
    lookup only -- not a user selection -- so an unresolved stem-derived
    key still degrades gracefully to a generic profile rather than failing
    a run where no entity was actually chosen."""
    key = entity_key or None   # the UI's select input sends "" when unset, not None
    explicit = key is not None
    if key is None and mapping_file:
        key = Path(mapping_file).stem
        if key.endswith(".mapping"):
            key = key[: -len(".mapping")]

    try:
        entities = configs.load_entities(entities_path)
    except (OSError, configs.ConfigValidationError) as e:
        if explicit:
            raise EntityResolutionError(
                f"entity {key!r} could not be resolved: entities.yaml unreadable at "
                f"{Path(entities_path).resolve()} ({e})"
            ) from e
        return configs.EntityProfile(key=key or "UNKNOWN", name=key or "Unknown", pan="", status="Individual")

    if key and key in entities:
        return entities[key]

    if explicit:
        raise EntityResolutionError(
            f"entity {key!r} not found in {Path(entities_path).resolve()}"
        )
    return configs.EntityProfile(key=key or "UNKNOWN", name=key or "Unknown", pan="", status="Individual")


def _resolve_regime(
    regime_override: str | None, form16_data, entity: "configs.EntityProfile", ay: str,
) -> tuple[str, list[str]]:
    """Resolve the regime actually used to build the workbook (PR 2: Form 16
    tax-regime extraction). Priority, highest first:

      1. An explicit regime_override -- a deliberate human choice, always
         wins, even when it disagrees with what Form 16 says.
      2. Form16Data.regime -- derived from the actual signed 115BAC(1A)
         election on the document itself (see parse_form16.py), more
         authoritative than a config default because it is the real
         election for this filing, not a config default.
      3. The entity's configured regime_by_ay/default_regime (unchanged
         fallback from before this PR).

    Never silently guesses: when (1) and (2) disagree, or when neither (1)
    nor a determinable (2) is available and (3) is used as an uncorroborated
    fallback, a WARNING-tier line (presentation.py's
    REGIME_OVERRIDE_MISMATCH_WARNING_MARKER /
    REGIME_UNDETERMINED_WARNING_MARKER) is returned alongside the resolved
    regime so the disagreement/uncertainty is surfaced in the run summary,
    never swallowed. Neither warning blocks the build or flips the exit
    code (see agent.py's main())."""
    lines: list[str] = []
    form16_regime = getattr(form16_data, "regime", None) if form16_data is not None else None

    if regime_override:
        if form16_regime is not None and form16_regime != regime_override:
            lines.append(
                f"{presentation.REGIME_OVERRIDE_MISMATCH_WARNING_MARKER} "
                f"(override={regime_override!r}, Form 16's 115BAC(1A) election implies "
                f"{form16_regime!r}) -- the explicit override is used; workbook still written -- "
                "review before filing."
            )
        return regime_override, lines

    if form16_regime is not None:
        return form16_regime, lines

    fallback = entity.regime_by_ay.get(ay, entity.default_regime)
    if form16_data is not None and getattr(form16_data, "regime_unparsed_reason", None):
        lines.append(
            f"{presentation.REGIME_UNDETERMINED_WARNING_MARKER} "
            f"({form16_data.regime_unparsed_reason}) -- falling back to the entity's configured "
            f"regime ({fallback!r}), NOT corroborated by Form 16 -- review before filing."
        )
    return fallback, lines


def _confirmed_advance_pairs(entity, year_key: str | None, entities_path) -> tuple[list, list[str]]:
    """ITR-33: the (date, amount) pairs ticked in this entity's saved Advance Tax paid list for the year
    (Data/advance_tax/paid/), and plain lines to report. Read only; never raises. No list, or a list
    that cannot be read, confirms nothing: held payments stay held."""
    if not year_key or entity.key == "UNKNOWN":
        return [], []
    try:
        import advance_tax_paid  # noqa: PLC0415
        lines = advance_tax_paid.load_paid(entity.key, year_key, Path(entities_path).parent.parent)
    except ValueError as e:
        return [], [f"Advance Tax paid list: could not be read ({e}); advance tax outside an instalment "
                    "window stays held."]
    pairs = advance_tax_paid.confirmed_pairs(lines)
    return pairs, ([f"Advance Tax paid list: {len(pairs)} payment(s) outside an instalment window "
                    "confirmed there."] if pairs else [])


def _interest_terms_stop(rules_dir, year_key: str) -> str:
    """ITR-34: why the advance-tax interest terms in the year's rules file cannot be used, or ""."""
    try:
        rules = rules_engine.load_rules([rules_dir, rules_engine.canonical_rules_dir()], year_key)
    except rules_engine.RulesError:
        return ""                  # no rules for the year: the workbook step reports that itself
    try:
        interest_234.terms_from_rules(rules)
    except rules_engine.RulesError as e:
        return str(e)
    return ""


def _build_and_write_workbook(
    tree, book, result, form16_data, year_key: str | None, failures: list, book_cross_check: list,
    output_path: str, mapping_file: str | None, entity: "configs.EntityProfile",
    rules_dir: str, scrips_path: str, as26_workbook: str | None = None,
    regime_override: str | None = None, mapping_entries: dict | None = None,
    foreign_report_xlsx: str | None = None,
    book_file: str | None = None,
    entities_path: str = "Data/itr/entities.yaml",
) -> list[str]:
    """Builds the full schedule model + formula-driven workbook (plan
    sections 2.2/3) whenever mapping resolution ran at all. Returns extra
    summary lines describing what happened; the caller still writes a stub
    workbook on any failure so a run never crashes for a schedule/rules
    problem outside this batch's control (e.g. no rules config for this
    year yet). `entity` is resolved once by the caller (run()) rather than
    re-resolved here, so the Form16 PAN auto-derivation (B7) and this
    schedule build always agree on the same profile.

    2026-07-16 Part 1: a resolved-but-partial mapping (result.blocked,
    i.e. some leaves unmapped) NO LONGER skips the build -- every unmapped
    leaf routes into schedules.py's UNCLASSIFIED/REVIEW bucket instead
    (build_unclassified) and the full workbook still builds with loud
    call-outs (write_workbook.py). Only result is None (a mapping
    VALIDATION ERROR -- a config bug, not a review case) or a missing
    year_key still skips the build entirely."""
    if result is None or year_key is None:
        return []

    # Base-then-overlay (2026-07-24 handover): `rules_dir` is the overlay
    # (normally-empty, user-hand-tunable) dir; the canonical, shipped-in-App
    # base is always appended underneath so a bare/empty overlay still
    # resolves rules, and an overlay file with a matching AY wins.
    rules_search_dirs = [rules_dir, rules_engine.canonical_rules_dir()]
    try:
        rules = rules_engine.load_rules(rules_search_dirs, year_key)
    except rules_engine.RulesError as e:
        return [f"Workbook: rules config unavailable ({e}) -- stub workbook only."]

    ay = _fy_to_ay(year_key)
    regime, regime_lines = _resolve_regime(regime_override, form16_data, entity, ay)
    audit_case = entity.audit_case_by_ay.get(ay, entity.audit_case)
    due_class = configs.resolve_due_class(entity, ay)   # ITR-27: picks the s.139(1) due date
    foreign_dividends_in_book = entity.foreign_dividends_in_book_by_ay.get(ay, entity.foreign_dividends_in_book)

    scrips = {}
    if Path(scrips_path).is_file():
        scrips = configs.load_scrips(scrips_path)
    fmv_tables = sch.load_fmv_tables(
        overlay_path=Path(scrips_path).parent / sch.CORPORATE_ACTIONS_OVERLAY_NAME)

    as26_data = None
    as26_lines: list[str] = []
    if as26_workbook:
        try:
            as26_data = as26_engine.parse_as26_workbook(as26_workbook)
            as26_lines.append(
                f"26AS: loaded {len(as26_data.transactions)} transaction(s) from "
                f"{Path(as26_workbook).name} -- driving 234C quarter buckets + TaxesPaid tie-out."
            )
        except (OSError, KeyError, InvalidFileException) as e:
            as26_lines.append(f"26AS: workbook unreadable ({e}) -- book-date buckets only, tie-out skipped.")

    foreign_report = None
    foreign_lines: list[str] = []
    if foreign_report_xlsx:
        try:
            foreign_report = foreign_engine.load_foreign_income_report(foreign_report_xlsx)
            foreign_lines.append(
                f"Foreign report: parsed {Path(foreign_report_xlsx).name} -- "
                f"{len(foreign_report.schedule_fa.equity_lots)} Schedule FA lot(s), "
                f"{len(foreign_report.schedule_fsi.rows)} Schedule FSI row(s), "
                f"{len(foreign_report.form_67.rows)} Form 67 row(s). See ScheduleFA/ScheduleFSI/"
                "Form67/ScheduleTR sheets; the AL_FOREIGN book roll-up on ScheduleFA remains a "
                "separate, independent cross-check."
            )
            for w in foreign_report.warnings:
                foreign_lines.append(f"Foreign report: {w}")
        except foreign_engine.ForeignReportError as e:
            foreign_lines.append(
                f"Foreign report: {Path(foreign_report_xlsx).name} unreadable ({e}) -- "
                "Schedule FA falls back to the AL_FOREIGN book roll-up only."
            )

    # ITR-31 Part B: the next year's book, read only, for tax paid and entries dated after year end.
    later_lines: list[str] = []
    later_findings = None
    if year_key:
        later_book_obj, later_note = later_book_mod.load_later_book(
            entity.key if entity.key != "UNKNOWN" else None, year_key, entities_path)
        later_findings = later_book_mod.collect(later_book_obj, later_note, year_key, result.resolved,
                                                mapping_entries)
        later_lines.append(later_note)
        if later_findings.sat_paid:
            total_sat = sum(r["amount"] for r in later_findings.sat_paid)
            later_lines.append(
                f"Paid after year end: {len(later_findings.sat_paid)} self-assessment tax posting(s), "
                f"Rs {total_sat:,.2f}, added to Taxes Paid (dated, on the TaxesPaid sheet).")
        if later_findings.adv_review:
            later_lines.append(
                f"Advance tax dated after year end: {len(later_findings.adv_review)} posting(s) listed on the "
                "TaxesPaid sheet for review only; not added and not in the 234C instalments.")
        if later_findings.income_review:
            later_lines.append(
                f"Check: dated after year end -- {len(later_findings.income_review)} income posting(s) to review "
                f"(late-booked kinds, or Rs {later_findings.threshold:,.0f} or more). Not in any income figure.")

    # ITR-33: advance tax outside an instalment window counts only when ticked in the saved paid list.
    confirmed_advance, confirmed_lines = _confirmed_advance_pairs(entity, year_key, entities_path)
    later_lines.extend(confirmed_lines)

    try:
        model = sch.build_all_schedules(
            tree, result.resolved, book, form16_data, year_key, rules, regime,
            entity.status, entity.dob, scrips, fmv_tables, as26_data, result.unmapped,
            residency=entity.residency, audit_case=audit_case,
            audit_case_basis=entity.audit_case_basis, due_class=due_class,
            foreign_report=foreign_report,
            foreign_dividends_in_book=foreign_dividends_in_book,
            firm_pan=getattr(entity, "partner_firm_pan", ""),
            later=later_findings, confirmed_advance=confirmed_advance,
        )
    except foreign_tax_engine.ForeignDoubleCountError as e:
        # ITR-06: a LOUD stop. The same foreign dividends would be counted from
        # the book and from the broker report; nothing is built.
        msg = str(e)
        _write_stub_workbook(output_path, msg)
        return [msg]

    model.mapping_empty = not result.resolved

    form16_cross_check = book_verify.cross_check_form16(tree, result.resolved, form16_data) if form16_data else []
    # GAP B -- Form16<->26AS s.192 salary TDS cross-check: independent of the
    # Book<->Form16 check above (a mismatch here means Form16 and 26AS
    # disagree with EACH OTHER, regardless of what the books say). Attached
    # onto model.taxes_paid (not threaded as its own write_workbook param)
    # since that schedule already carries the sibling as26 tie-out and is
    # what presentation.py's Statement-of-Income banner and
    # write_reconciliation_sheet both read from.
    model.taxes_paid.form16_26as_salary_results = (
        book_verify.cross_check_form16_26as_salary(form16_data, as26_data, rules.common.get("tds_sections", {}))
        if form16_data else []
    )
    user_rules = rules_engine.load_user_rules(rules_search_dirs)

    write_workbook.write_workbook(
        output_path, tree, model, rules, user_rules, entity, regime, year_key,
        form16_data.opted_out_115bac if form16_data else None,
        failures, book_cross_check, form16_cross_check, result.unmapped,
        Path(mapping_file).name if mapping_file else "none",
        datetime.datetime.now().isoformat(timespec="seconds"), {},
        result.resolved, mapping_entries,
    )
    lines = [
        f"Workbook: full schedule model built for {rules.year_label} (regime={regime}), "
        f"written to {Path(output_path).name}.",
    ]
    lines.extend(regime_lines)
    terms = model.interest_234.terms
    if terms is not None and terms.note():
        lines.append(terms.note())
    lines.extend(later_lines)
    all_not_counted = model.taxes_paid.sat_in_year_not_counted
    shaped = [r for r in all_not_counted if r.get("reason")]
    not_counted = [r for r in all_not_counted if not r.get("reason")]
    if shaped:
        lines.append(
            f"Self-assessment tax: {len(shaped)} posting(s) dated 31 March look like a year-end close, not a "
            "payment, so they are NOT counted (listed with the reason on the TaxesPaid sheet).")
    if not_counted:
        lines.append(
            f"Self-assessment tax: {len(not_counted)} posting(s), Rs {sum(r['amount'] for r in not_counted):,.2f}, "
            "are dated inside the year before 31 March. That is normally last year's tax paid in this year, so "
            "it is NOT counted (listed with dates on the TaxesPaid sheet). Tax is counted by payment date: "
            "1 April to the next 31 March, plus an entry dated 31 March.")
    if model.mapping_empty:
        lines.append(
            f"{presentation.EMPTY_MAPPING_ERROR_MARKER} -- workbook written but every figure is "
            "unclassified; see the red banner on Statement of Income. DO NOT FILE."
        )
    if result.unmapped:
        n = len(result.unmapped)
        total = sum(leaf.total or 0.0 for leaf in result.unmapped)
        lines.append(
            f"Workbook: {n} account(s) unclassified (Rs {total:,.2f} total) -- routed to the "
            "UNCLASSIFIED/REVIEW bucket; DRAFT tax + worst-case upper bound shown on Computation "
            "(NOT filing-ready). See Unclassified / Mapping Review sheets."
        )
    # ITR-15: the partner s.194T double-count RED FLAG lines. run() lifts them to
    # the very top of the result; they never stop the run or change the credit.
    lines.extend(w for w in model.taxes_paid.double_count_warnings if w.startswith(RED_FLAG_PREFIX))
    lines.extend(as26_lines)
    lines.extend(foreign_lines)
    if foreign_report is not None and not foreign_dividends_in_book:
        # ITR-09: an importable journal for the report's foreign dividends.
        lines.extend(fdj.run_for_workbook(entity, foreign_report, book, book_file, output_path))
    ft = model.foreign_tax
    if ft is not None and ft.active:
        for w in ft.warnings:
            lines.append(f"Foreign tax: {w}")
        if ft.relief_claimed:
            lines.append(
                f"Foreign tax credit: relief Rs {ft.relief_total:,.2f} claimed (lower of foreign tax and "
                "Indian tax, per country; see ForeignTax sheet). " + foreign_tax_engine.FORM_67_LINE
            )
        elif ft.book_foreign_tax or ft.report_foreign_tax:
            lines.append(
                "Foreign tax credit: foreign tax is present but NO relief is claimed (country unknown "
                "or no Indian tax on that income). It is not treated as TDS."
            )
    if model.taxes_paid.as26_available and not model.taxes_paid.tie_out_ok:
        for c in model.taxes_paid.tie_out_conflicts:
            lines.append(
                f"26AS tie-out CONFLICT -- {c['category']}: book={c['book']:.2f} "
                f"26AS={c['as26']:.2f} diff={c['diff']:.2f} (see TaxesPaid/Reconciliation sheets)."
            )
    if model.capital_gains.unresolved_scrips:
        lines.append(
            "Workbook: FMV lookup FAILED for scrip(s) (fail-loud, review scrips.yaml): "
            + ", ".join(model.capital_gains.unresolved_scrips)
        )
        for msg in model.capital_gains.fmv_failures:
            lines.append(f"Workbook: FMV corporate action -- {msg}")
    if not model.capital_gains.reconciliation_ok:
        # "Banner, no abort" (2026-07-19 CG gain-split-vs-action fix): the
        # workbook above has ALREADY been written in full, with a matching
        # top-of-sheet ERROR banner on the CG and Statement of Income sheets
        # (see presentation.py's _write_cg_error_banner). This line's job is
        # only to carry presentation.CG_RECONCILIATION_ERROR_MARKER into the
        # run() summary so that main()'s process-level exit code below (and
        # any other caller grepping the summary) can detect the mismatch.
        lines.append(
            f"{presentation.CG_RECONCILIATION_ERROR_MARKER} "
            f"(diff {model.capital_gains.reconciliation_diff:,.2f}) -- workbook still written "
            "(see ERROR banner on CG / Statement of Income sheets) -- DO NOT FILE without review."
        )
    if model.taxes_paid.unclassified_sections:
        # Visible, non-fatal WARNING (2026-07-23 26AS s.193-drop fix;
        # downgraded from an ERROR/exit-1 banner to a WARNING on 2026-07-24
        # -- a genuinely unrecognised section is worth a human's attention,
        # but must NOT be confused with an actual reconciliation failure
        # like the CG/Salary checks above, and must NOT flip the process
        # exit code: a section recognised under any tds_sections category
        # -- e.g. ordinary s.192 salary TDS, which every salaried taxpayer's
        # 26AS carries -- is never routed here at all (see
        # TaxesPaidSchedule.unclassified_sections docstring), so this only
        # fires for a section in none of them). The workbook has ALREADY
        # been written in full, with a matching top-of-sheet WARNING banner
        # on the Statement of Income sheet (see
        # presentation._write_taxes_paid_unclassified_banner) and a detail
        # row on the TaxesPaid working sheet. This line's job is only to
        # carry presentation.TAXES_PAID_UNCLASSIFIED_SECTION_WARNING_MARKER
        # into the run() summary for visibility (unlike the ERROR markers,
        # main() does NOT grep for this one to set the exit code).
        total_at_stake = sum(i["amount"] for i in model.taxes_paid.unclassified_sections)
        sections = ", ".join(sorted({i["section"] for i in model.taxes_paid.unclassified_sections}))
        lines.append(
            f"{presentation.TAXES_PAID_UNCLASSIFIED_SECTION_WARNING_MARKER} "
            f"(section(s) {sections}, Rs {total_at_stake:,.2f} TDS at stake) -- workbook still "
            "written (see WARNING banner on Statement of Income / TaxesPaid sheets) -- review "
            "before filing."
        )
    if not model.salary.reconciliation_ok:
        # "Banner, no abort" (2026-07-22 salary-gross fix), same contract as
        # the CG reconciliation check above: the workbook has ALREADY been
        # written in full, with a matching top-of-sheet ERROR banner on the
        # Salary and Statement of Income sheets (see
        # presentation._write_salary_error_banner). This line's job is only
        # to carry presentation.SALARY_RECONCILIATION_ERROR_MARKER into the
        # run() summary so that main()'s process-level exit code below (and
        # any other caller grepping the summary) can detect the mismatch.
        lines.append(
            f"{presentation.SALARY_RECONCILIATION_ERROR_MARKER} "
            f"(diff {model.salary.reconciliation_diff:,.2f}) -- workbook still written "
            "(see ERROR banner on Salary / Statement of Income sheets) -- DO NOT FILE without review."
        )
    form16_26as_mismatches = [r for r in model.taxes_paid.form16_26as_salary_results if not r.ok]
    if form16_26as_mismatches:
        # "Banner, no abort" (GAP B), same contract as the CG/Salary
        # reconciliation checks above: the workbook has ALREADY been written
        # in full, with a matching top-of-sheet ERROR banner on the
        # Statement of Income sheet (see
        # presentation._write_form16_26as_salary_error_banner) and a
        # per-TAN OK/MISMATCH breakdown on the Reconciliation sheet. This
        # line's job is only to carry
        # presentation.FORM16_26AS_SALARY_MISMATCH_ERROR_MARKER into the
        # run() summary so that main()'s process-level exit code below (and
        # any other caller grepping the summary) can detect the mismatch.
        tans = ", ".join(r.tan for r in form16_26as_mismatches)
        lines.append(
            f"{presentation.FORM16_26AS_SALARY_MISMATCH_ERROR_MARKER} "
            f"(TAN(s) {tans}) -- workbook still written "
            "(see ERROR banner on Statement of Income sheet / Reconciliation sheet) -- "
            "DO NOT FILE without review."
        )
    return lines


def _pick_book(book_file: str | None, entity, year_key: str, entities_path: str) -> tuple[str | None, str]:
    """(book path, where it came from), or (None, why there is none).

    A book picked on the screen wins (the screen fills it from the entity's registered book for the
    year, so normally the two are the same file); else the entity's registered book for exactly this
    year. Never another year's book."""
    registered = book_tree.registered_book(entity.key if entity.key != "UNKNOWN" else None, year_key, entities_path)
    if (book_file or "").strip():
        same = False
        if registered is not None:
            try:
                same = Path(book_file).resolve() == registered.resolve()
            except OSError:
                same = False
        return book_file, (f"the entity's registered book for FY {year_key}" if same else "picked on the screen")
    if registered is not None:
        return str(registered), f"the entity's registered book for FY {year_key}"
    return None, (
        f"no GnuCash book is registered for {entity.key if entity.key != 'UNKNOWN' else 'this entity'} "
        f"for FY {year_key}"
    )


def run(
    output_path: str,
    book_file: str | None = None,
    mapping_file: str | None = None,
    form16_pdf: str | None = None,
    form16_pan: str | None = None,
    as26_workbook: str | None = None,
    foreign_report_xlsx: str | None = None,
    config_path: str = "config.yaml",
    model_override: str | None = None,
    entities_path: str = "Data/itr/entities.yaml",
    entity_key: str | None = None,
    rules_dir: str = "Data/itr/rules",
    scrips_path: str = "Data/itr/scrips.yaml",
    ay: str | None = None,
    regime_override: str | None = None,
) -> str:
    """
    Read the entity's GnuCash book for the Year (ay) up to 31 March of that year, run the identity
    checks on the account tree worked out from it (ITR-31: no balance-sheet export any more), and
    (when a mapping_file resolves every leaf) build the full schedule
    model and write the standardized, formula-driven ITR workbook (plan
    section 2.2) at output_path. Deterministic core -- no LLM unless
    mapping_file surfaces unmapped accounts, in which case an optional tag
    suggestion is attempted (scripts/suggest.py) and degrades gracefully to
    none when no LLM endpoint is configured.

    book_file is the book to read; blank means the entity's registered book for the Year. The book
    also feeds CG-lot reconstruction + dividend/interest quarter bucketing, and a check of each
    income/expense account's balance against the year's own activity (a mismatch means an earlier
    year was not closed). When
    mapping_file is supplied, resolves every leaf to a tag (plan section
    3.1); any unmapped leaf (2026-07-16 Part 1) routes into the
    UNCLASSIFIED/REVIEW bucket instead of blocking the build, sets the
    run's status to "BUILT -- N REVIEW ITEM(S)", and writes a
    <output_path>-proposed-mappings.yaml snippet -- the full workbook still
    builds, with a DRAFT tax figure (resolved items only) and a worst-case
    upper bound shown alongside, neither presented as filing-ready.

    When form16_pdf is supplied, parses the Part B/Annexure-I salary
    computation and feeds the Salary schedule + the two Book<->Form16
    cross-checks (when mapping_file is ALSO supplied). form16_pan is the
    decryption password (TRACES convention: password == employee PAN);
    never stored. Batch 7: form16_pan is no longer a skill.yaml UI input --
    the entity resolved from entity_key/entities.yaml already carries its
    PAN, so it is used automatically as the decrypt password when
    form16_pan is not explicitly passed (the explicit kwarg still wins, for
    programmatic callers/tests that need to override it).

    entities_path/entity_key/rules_dir/scrips_path remain keyword-only
    conveniences for the schedules/rules engine; entity_key is now also the
    ITR Workbook skill.yaml's `entity` dropdown value (Batch 7,
    options_from: itr_entities), defaulting to the mapping_file's stem when
    omitted. They default to the production Data/itr/ convention paths.

    ay is the skill.yaml `ay` dropdown's selected canonical income-year key
    (options_from: itr_ay_years, e.g. "2025-26"). ITR-31: it is the only source of the year now
    (the balance-sheet export's own date is gone), so a blank or malformed Year stops the run with
    an ERROR summary and a stub workbook. The book is read up to 31 March of that year; a book with
    no entries in the year also stops the run.

    regime_override (Batch 7), when supplied, is the skill.yaml `regime`
    dropdown's value ("new"/"old") and overrides the entity's configured
    default_regime/regime_by_ay for this run only; leave unset/blank to use
    the entity's configured regime.

    PR 2 (Form16 tax-regime extraction): when form16_pdf is supplied and Part
    B states a "Whether opting out of taxation u/s 115BAC(1A)?" Yes/No
    election, that election is parsed into a regime too (Yes -> "old", No ->
    "new") and now feeds this same resolution, in this priority order:
    regime_override (always wins, even over Form 16) > Form16's own parsed
    regime (more authoritative than a config default -- it is the actual
    signed election for this filing) > the entity's configured
    regime_by_ay/default_regime (unchanged fallback). Regime is NEVER
    silently defaulted when it cannot be determined: an explicit override
    that disagrees with what Form 16 states is surfaced as a WARNING line
    (presentation.REGIME_OVERRIDE_MISMATCH_WARNING_MARKER) in the run
    summary, and falling back to the entity's config with no corroboration
    from a parsed Form 16 (its 115BAC(1A) election missing/unparseable) is
    surfaced as another WARNING line
    (presentation.REGIME_UNDETERMINED_WARNING_MARKER). Neither warning
    blocks the build or flips main()'s exit code -- the workbook is always
    written using the resolved regime; both are "review before filing"
    signals.

    as26_workbook (CF5), when supplied, is the 26AS skill's own output
    workbook (scripts/as26.py reads its Part I sheet). Its transaction
    dates become the authoritative source for the dividend/interest 234C
    quarter buckets on the OtherSources sheet (overriding the book-date
    buckets, plan D17), and its per-transaction tax_deducted totals feed
    the TaxesPaid sheet's 26AS tie-out -- any book-vs-26AS TDS mismatch on
    interest or dividend is flagged as a CONFLICT on both the TaxesPaid and
    Reconciliation sheets, never silently reconciled. Falls back to
    book-date buckets and a skipped tie-out when omitted or unreadable.

    foreign_report_xlsx, when supplied, is a foreign broker's own
    "consolidated tax report" workbook (scripts/parse_foreign.py). It fills
    Schedule FA (A2 custodial accounts + A3 equity/debt interest, one row
    per acquisition lot -- never deduped by entity name), Schedule FSI,
    Form 67, and Schedule TR as their own sheets. The existing
    AL_FOREIGN-flagged book roll-up on ScheduleFA keeps running exactly as
    before, unconditionally, as an independent and separately-labelled
    cross-check beneath the parsed report's own figures -- it is never
    merged into them. Any cell the source report left as a placeholder
    ("-", "#", "*") or instructional prose is rendered as an explicit
    flagged string, never blank and never coerced to 0. Falls back to the
    AL_FOREIGN roll-up only when omitted or unreadable; a run with no
    foreign_report_xlsx supplied is byte-identical to a run before this
    parameter existed.
    """
    try:
        fin_year.check()                  # a bad tax rules file stops every run first
    except fin_year.YearRuleError as e:
        summary = f"ERROR: {str(e).rstrip('.')}. Nothing was built."
        _write_stub_workbook(output_path, summary)
        return summary
    try:
        entity = _resolve_entity(mapping_file, entities_path, entity_key)
    except EntityResolutionError as e:
        summary = f"ERROR: {e}"
        _write_stub_workbook(output_path, summary)
        return summary

    if mapping_file:
        # ITR-08: another entity's mapping is never used for this entity.
        try:
            known = list(configs.load_entities(entities_path))
        except Exception:  # noqa: BLE001 -- unreadable entities file is reported elsewhere
            known = []
        from agents import entity_scope  # noqa: PLC0415
        verdict, why = entity_scope.check_mapping_owner(mapping_file, entity.key, known)
        if verdict == "mismatch":
            summary = f"ERROR: {why}. Nothing was built; pick this entity's own mapping or leave the choice on the saved mapping."
            _write_stub_workbook(output_path, summary)
            return summary

    auto_derived_note: str | None = None
    if not mapping_file and entity_key:
        # B(i): the entity dropdown never auto-attached the entity's own
        # mapping file, so a mapping-less run for an entity that already has
        # an approved mapping silently produced an empty stub. Default to
        # <entities_path's data-root>/itr/mappings/<entity>.mapping.yaml
        # when it exists, and proceed as if it had been supplied.
        candidate = Path(entities_path).parent / "mappings" / f"{entity.key}.mapping.yaml"
        if candidate.is_file():
            mapping_file = str(candidate)
            auto_derived_note = (
                f"Mapping: auto-derived {candidate.name} for entity {entity.key!r} "
                "(no override chosen)."
            )

    effective_form16_pan = form16_pan if form16_pan is not None else (entity.pan or None)

    why_not = _check_year_key(ay)
    if why_not:
        summary = (f"ERROR: {why_not}. Pick the Year (tax year) on the screen, then run again. "
                   "Nothing was built.")
        _write_stub_workbook(output_path, summary)
        return summary
    moved = fin_year.stop_text(int(ay[:4]))
    if moved:
        summary = moved + " Nothing was built."
        _write_stub_workbook(output_path, summary)
        return summary
    terms_stop = _interest_terms_stop(rules_dir, ay)
    if terms_stop:
        summary = f"ERROR: {terms_stop} Nothing was built."
        _write_stub_workbook(output_path, summary)
        return summary
    book_path, book_source = _pick_book(book_file, entity, ay, entities_path)
    if book_path is None:
        summary = (f"ERROR: {book_source}. Register the book for this year on the Entities screen "
                   "(or pick the book on the screen), then run again. Nothing was built.")
        _write_stub_workbook(output_path, summary)
        return summary

    summary, tree, book, failures, book_cross_check, result, form16_data, year_key, status, mapping_entries = _verify_summary(
        book_path, ay, book_source, mapping_file, form16_pdf, effective_form16_pan, output_path, config_path,
        model_override,
        entity_key=(entity.key if (entity_key or mapping_file) and entity.key != "UNKNOWN" else None),
    )
    if auto_derived_note:
        summary = auto_derived_note + "\n\n" + summary

    if tree is None:
        _write_stub_workbook(output_path, summary)
        return summary

    if status == CANCELLED:
        # Stop pressed mid-run: only a stub that SAYS it is not a workbook.
        _write_stub_workbook(output_path, summary)
        return summary

    # AUD-25: the red flags among the failures lead the result, whatever the build says.
    top_flags = [f for f in failures if f.startswith(RED_FLAG_PREFIX)]

    extra_lines = _build_and_write_workbook(
        tree, book, result, form16_data, year_key, failures, book_cross_check, output_path,
        mapping_file, entity, rules_dir, scrips_path, as26_workbook, regime_override, mapping_entries,
        foreign_report_xlsx=foreign_report_xlsx, book_file=book_path, entities_path=entities_path,
    )
    if extra_lines:
        # ITR-15: RED FLAG lines go to the TOP of the result (like the HELD line).
        flags = top_flags + [ln for ln in extra_lines if ln.startswith(RED_FLAG_PREFIX)]
        extra_lines = [ln for ln in extra_lines if not ln.startswith(RED_FLAG_PREFIX)]
        summary = summary + "\n\n" + "\n".join(extra_lines)
        if flags:
            summary = "\n".join(flags) + "\n\n" + summary
    else:
        _write_stub_workbook(output_path, summary)
        if top_flags:
            summary = "\n".join(top_flags) + "\n\n" + summary

    return summary


def main(argv: list[str] | None = None) -> int:
    """Standalone CLI wrapper around run() (this skill is normally invoked
    in-process via skill.yaml's `mode: "direct"` / `entry_point: "agent:run"`,
    through the registry or the Gradio UI's background thread -- see
    ui/_runner.py -- so no OS-process exit code previously existed for it).
    Added for the CG-reconciliation "banner, no abort" fail-loud requirement
    (2026-07-19 CG gain-split-vs-action fix): the workbook is ALWAYS written
    in full, but a genuine CG control mismatch must still be impossible to
    miss for a process/CI caller, so this wrapper greps run()'s returned
    summary for presentation.CG_RECONCILIATION_ERROR_MARKER and turns that
    into a non-zero exit code plus a stderr line, mirroring this repo's
    other skills' `def main() -> int: ... print("ERROR: ...", file=sys.stderr);
    return 1` convention (e.g. skill_krc/scripts/parse_krc_ledger.py)."""
    parser = argparse.ArgumentParser(
        description="Build the ITR workbook from the command line (wraps agent.run()).",
    )
    parser.add_argument("output_path", help="Path to write the .xlsx workbook to.")
    parser.add_argument("--book-file", dest="book_file", default=None)
    parser.add_argument("--mapping-file", dest="mapping_file", default=None)
    parser.add_argument("--form16-pdf", dest="form16_pdf", default=None)
    parser.add_argument("--form16-pan", dest="form16_pan", default=None)
    parser.add_argument("--as26-workbook", dest="as26_workbook", default=None)
    parser.add_argument("--foreign-report-xlsx", dest="foreign_report_xlsx", default=None)
    parser.add_argument("--config-path", dest="config_path", default="config.yaml")
    parser.add_argument("--model-override", dest="model_override", default=None)
    parser.add_argument("--entities-path", dest="entities_path", default="Data/itr/entities.yaml")
    parser.add_argument("--entity-key", dest="entity_key", default=None)
    parser.add_argument("--rules-dir", dest="rules_dir", default="Data/itr/rules")
    parser.add_argument("--scrips-path", dest="scrips_path", default="Data/itr/scrips.yaml")
    parser.add_argument("--ay", dest="ay", default=None)
    parser.add_argument("--regime-override", dest="regime_override", default=None)
    args = parser.parse_args(argv)

    summary = run(
        args.output_path, book_file=args.book_file, mapping_file=args.mapping_file,
        form16_pdf=args.form16_pdf, form16_pan=args.form16_pan, as26_workbook=args.as26_workbook,
        foreign_report_xlsx=args.foreign_report_xlsx,
        config_path=args.config_path, model_override=args.model_override,
        entities_path=args.entities_path, entity_key=args.entity_key, rules_dir=args.rules_dir,
        scrips_path=args.scrips_path, ay=args.ay, regime_override=args.regime_override,
    )
    print(summary)
    exit_code = 0
    if foreign_tax_engine.DOUBLE_COUNT_ERROR_MARKER in summary:
        print(
            f"{foreign_tax_engine.DOUBLE_COUNT_ERROR_MARKER} -- nothing was built; fix "
            "foreign_dividends_in_book or the foreign flag on the book accounts.",
            file=sys.stderr,
        )
        exit_code = 1
    if presentation.CG_RECONCILIATION_ERROR_MARKER in summary:
        print(
            f"{presentation.CG_RECONCILIATION_ERROR_MARKER} -- workbook was written but "
            "MUST be reviewed before filing (see ERROR banner on CG / Statement of Income "
            "sheets).",
            file=sys.stderr,
        )
        exit_code = 1
    if presentation.EMPTY_MAPPING_ERROR_MARKER in summary:
        print(
            f"{presentation.EMPTY_MAPPING_ERROR_MARKER} -- the mapping resolved no account; "
            "assign tags in the ITR Mapping tab before relying on this workbook.",
            file=sys.stderr,
        )
        exit_code = 1
    if presentation.SALARY_RECONCILIATION_ERROR_MARKER in summary:
        print(
            f"{presentation.SALARY_RECONCILIATION_ERROR_MARKER} -- workbook was written but "
            "MUST be reviewed before filing (see ERROR banner on Salary / Statement of Income "
            "sheets).",
            file=sys.stderr,
        )
        exit_code = 1
    if presentation.FORM16_26AS_SALARY_MISMATCH_ERROR_MARKER in summary:
        # GAP B -- same "banner, no abort" contract as CG/Salary above: a
        # Form16-vs-26AS s.192 salary TDS mismatch is a real filing/
        # processing risk (a TDS credit claim 26AS does not back up), so it
        # gets the same ERROR-tier exit-code flip.
        print(
            f"{presentation.FORM16_26AS_SALARY_MISMATCH_ERROR_MARKER} -- workbook was written but "
            "MUST be reviewed before filing (see ERROR banner on Statement of Income sheet / "
            "Reconciliation sheet).",
            file=sys.stderr,
        )
        exit_code = 1
    if presentation.TAXES_PAID_UNCLASSIFIED_SECTION_WARNING_MARKER in summary:
        # Non-fatal by design (2026-07-24 downgrade -- see
        # TaxesPaidSchedule.unclassified_sections and the presentation.py
        # marker docstrings): visible on stderr and on the workbook's WARNING
        # banner, but does NOT set exit_code -- a section recognised under
        # any tds_sections category (e.g. ordinary s.192 salary TDS) never
        # reaches this marker at all, so what does reach it is worth a look,
        # not a build failure.
        print(
            f"{presentation.TAXES_PAID_UNCLASSIFIED_SECTION_WARNING_MARKER} -- workbook was "
            "written; review before filing (see WARNING banner on Statement of Income / "
            "TaxesPaid sheets).",
            file=sys.stderr,
        )
    if presentation.REGIME_OVERRIDE_MISMATCH_WARNING_MARKER in summary:
        # PR 2 -- non-fatal by design (see presentation.py's marker
        # docstring): the explicit --regime-override always wins and the
        # workbook is written using it, but the disagreement with Form 16's
        # own 115BAC(1A) election must still be impossible to miss.
        print(
            f"{presentation.REGIME_OVERRIDE_MISMATCH_WARNING_MARKER} -- workbook was written "
            "using the explicit override; review before filing (see run summary for detail).",
            file=sys.stderr,
        )
    if presentation.REGIME_UNDETERMINED_WARNING_MARKER in summary:
        # PR 2 -- non-fatal by design: the entity's configured regime is
        # used, but with no corroboration from Form 16 (its 115BAC(1A)
        # election missing/unparseable) -- old vs new regime are materially
        # different filings, so this must be surfaced, never silent.
        print(
            f"{presentation.REGIME_UNDETERMINED_WARNING_MARKER} -- workbook was written using "
            "the entity's configured regime, uncorroborated by Form 16; review before filing "
            "(see run summary for detail).",
            file=sys.stderr,
        )
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
