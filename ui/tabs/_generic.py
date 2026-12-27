"""
ui/tabs/_generic.py — registry-driven generic skill tab.

Builds a Gradio tab for any skill discovered by agents.registry, using
the metadata in skill.yaml to determine input fields, output type, and
execution flow. Replaces the hand-coded per-skill tab files.

The run handler follows the same accumulating-log + yield-from pattern
used by the per-skill tab files this module replaced.

Supported input types (declared in skill.yaml):
  - "file"      → single file upload (gr.File)
  - "files"     → multi-file upload (gr.File with file_count="multiple").
                   Uploaded files are staged into a temp directory; the
                   input value passed to the skill is that directory path.
  - "select"    → dropdown with predefined choices (gr.Dropdown).
                   Requires "options: [...]" in skill.yaml, OR
                   "options_from: <key>" to resolve choices dynamically at
                   render time (with a refresh button) — see
                   _OPTIONS_FROM_RESOLVERS below. Allows custom values typed
                   by the user either way.
  - "directory"  → folder path (gr.Textbox plus a native Browse... button)
  - "text"       → free-text input (gr.Textbox)
  - "checkbox"   → a tick box (gr.Checkbox); its value reaches the skill as
                   "true" / "false". `reset_after_run: true` puts it back to off
                   when a run ends.
  - "password"   → masked free-text input (gr.Textbox, type="password").
                   Shoulder-surfing protection only — the value is passed as
                   a run arg, not stored at rest. Use for secrets that aren't
                   already covered by the Settings-tab API key.
"""
from __future__ import annotations

import contextlib
import contextvars
import re
import shutil
import time
import tempfile
from types import SimpleNamespace as _Run
import traceback
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

import gradio as gr

from .. import _config
from .. import _filedialog
from .. import _health
from .. import _help
from .. import _review_csv
from .. import _runner
from .. import _runhistory
from .. import _runlog
from . import _entity_book
from . import _year_pick

if TYPE_CHECKING:
    from agents.registry import SkillInfo


# ---------------------------------------------------------------------------
# Upload safety limits (security: finding #7)
#
# Gradio's file-type filter in gr.File is a browser-side hint only — it does
# not prevent a user from uploading an oversized or unexpected file via the
# API.  These constants are enforced server-side before any file is copied
# into the staging directory and fed to a native parser (Poppler, Tesseract,
# qpdf, pypdf).
#
# PATCH CADENCE NOTE: the native binaries bundled in vendor/ (Tesseract, Poppler,
# qpdf) should be updated on each release cycle.  Parser vulnerabilities in these
# binaries are the primary attack surface for untrusted document inputs.  Track
# their CVE feeds and update refresh_binaries.py SHA pins when new versions ship.
# ---------------------------------------------------------------------------

_MAX_UPLOAD_SIZE_BYTES: int = 100 * 1024 * 1024  # 100 MB per file
_MAX_FILE_COUNT: int = 20                          # max files per run

# Height (px) for single-file gr.File boxes. Gradio's default drop zone is
# sized for a scrolling list of uploads; a type: "file" input accepts exactly
# one, so the extra height is dead space that pushes the rest of the form
# below the fold. Multi-file ("files") boxes keep the default.
_SINGLE_FILE_HEIGHT: int = 95


# ---------------------------------------------------------------------------
# Shared helpers (same as the old hand-coded tabs).
# ---------------------------------------------------------------------------

_choices_cache: list[tuple[str, str]] | None = None
_choices_key: tuple | None = None   # UI-49: the endpoint the cache was filled for


def _active_endpoint_key() -> tuple:
    cfg = _config.load_portable_config()
    name = cfg.get("active_endpoint", "")
    ep = (cfg.get("endpoints") or {}).get(name) or {}
    return (name, ep.get("provider"), (ep.get("base_url") or "").rstrip("/"))


def _cache_valid() -> bool:
    """UI-49: the model list is cached for the ACTIVE endpoint only."""
    return _choices_cache is not None and _choices_key == _active_endpoint_key()


def invalidate_model_choices() -> None:
    """UI-49: forget the cached model list (an endpoint was switched/edited)."""
    global _choices_cache, _choices_key
    _choices_cache = None
    _choices_key = None


def _scan_output_files(match: str, file_types: tuple[str, ...]) -> list[tuple[str, str]]:
    """List files in the output dir for an 'output_file' picker, newest first.

    Returns (label, value) pairs where the label is the file NAME (so the
    dropdown shows the name, not a long truncated path) and the value is the
    full path passed to the skill. Uses the input's `match` glob (e.g.
    '*-26AS.xlsx') when given, otherwise '*<ext>' for each declared file type.
    """
    try:
        out_dir = _config.output_dir()
    except Exception:
        return []
    patterns = [match] if match else ([f"*{ext}" for ext in file_types] or ["*"])
    found: set = set()
    for pat in patterns:
        found.update(out_dir.glob(pat))
    files = sorted(found, key=lambda p: p.stat().st_mtime, reverse=True)
    return [(p.name, str(p)) for p in files[:30]]


# ---- Entity-scoped output pickers (UI-16) ---------------------------------
# An output_file picker with `entity_from:` lists only the files the selected
# entity owns. "(none)" is a real choice (value ""), the default is the
# entity's OWN newest file, and when there is none the picker says so rather
# than offering somebody else's file.

NONE_CHOICE = ("(none)", "")


def _entities_yaml_path():
    return _config.data_root_dir() / "itr" / "entities.yaml"


def build_run_kwargs(skill, input_map, out_path, legacy_cfg, model_choice, work_dir) -> dict:
    """Substitute the {token} placeholders in skill.run_args. `{config_path}` is
    the AI-model settings file; entity settings travel separately (the manifest
    passes `{data_root}/itr/entities.yaml`)."""
    kwargs: dict = {}
    for param, template in skill.run_args.items():
        val = template
        for inp_name, inp_val in input_map.items():
            val = val.replace(f"{{inputs.{inp_name}}}", inp_val)
        val = val.replace("{output_path}", str(out_path))
        val = val.replace("{output_path_dir}", str(out_path))
        val = val.replace("{config_path}", str(legacy_cfg))
        val = val.replace("{model_override}", model_choice or "")
        val = val.replace("{work_dir}", work_dir)
        val = val.replace("{data_root}", str(_config.data_root_dir()))
        # Don't pass empty model_override -- let the skill default.
        if param == "model_override" and val == "":
            val = None
        kwargs[param] = val
    return kwargs


def reply_label(skill) -> str:
    """Heading for the text a run returns. "Agent reply" only where a model
    actually answers (the skill needs an LLM); every deterministic skill
    shows "Result" (UI-20). Same flag that drives the "deterministic skill
    (no LLM required)" status line."""
    return "Agent reply" if getattr(getattr(skill, "requires", None), "llm", True) else "Result"


def llm_precheck_mode(skill) -> str:
    """"stop" (default) or "warn": what a failed pre-run endpoint check does,
    declared in skill.yaml (requires.llm_precheck). Never a skill name here."""
    return getattr(getattr(skill, "requires", None), "llm_precheck", "stop") or "stop"


def _endpoint_secret_values(ep: dict) -> list:
    """The endpoint's API key in every form it may appear (stored, decrypted,
    and the part after a "scheme:" prefix); only values of 6+ characters."""
    raw = str((ep or {}).get("api_key") or "")
    cands = {raw}
    try:
        if raw:
            cands.add(str(_config.decrypt_api_key(raw)))
    except Exception:  # noqa: BLE001 - an undecryptable key is simply not shown
        pass
    pieces = set()
    for c in cands:
        for piece in {c, c.split(":", 1)[-1]}:
            if len(piece) >= 6:
                pieces.add(piece)
    return sorted(pieces, key=len, reverse=True)


def _redact_endpoint_secrets(text, ep: dict) -> str:
    """Remove the endpoint's API key (stored and decrypted forms) from a line."""
    out = str(text or "")
    for piece in _endpoint_secret_values(ep):
        out = out.replace(piece, "[key hidden]")
    return out


_OWN_ELAPSED_PREFIX = "**Running** — still working"


def tick_log(log: list, line: str) -> None:
    """UI-36: a tick updates only the previous elapsed-time line. Any other
    status line (the endpoint-check result, a warning) is kept and the tick is
    added after it."""
    if log and log[-1].startswith(_OWN_ELAPSED_PREFIX):
        log[-1] = line
    else:
        log.append(line)


def llm_precheck_warning(active: str, health, ep: dict) -> str:
    """The loud line shown when a warn-mode pre-run check fails. It carries the
    status / HTTP code the check saw, never the key."""
    detail = _redact_endpoint_secrets(getattr(health, "detail", ""), ep)
    return (
        f"**WARNING: the AI endpoint '{active}' is {health.status}: {detail}.** "
        "The run goes on without it. Accounts that still have no tag will get NO AI "
        "suggestion; the result will say how many."
    )


def skill_uses_llm(skill_name: str) -> bool:
    """True when the named skill's manifest says it needs a model (requires.llm).
    Gates the LLM-endpoint health check on the custom tabs."""
    from agents.registry import get
    sk = get(skill_name)          # resolves an earlier name (alias) too
    if sk is not None:
        return bool(getattr(getattr(sk, "requires", None), "llm", True))
    return True


def reply_label_for(skill_name: str) -> str:
    """reply_label() for a skill looked up by manifest name (custom tabs)."""
    from agents.registry import get  # noqa: PLC0415
    sk = get(skill_name)          # resolves an earlier name (alias) too
    return reply_label(sk) if sk is not None else "Agent reply"


def _scoped_picker_state(inp, entity_key, fy=None):
    """(choices, default value, message) for an entity-scoped picker.

    `fy` (UI-18), when the form has a financial-year input, narrows the files
    to that year as well; blank means no year has been picked, so no filter.
    """
    from agents import entity_scope  # noqa: PLC0415
    if inp.match == entity_scope.MAPPING_MATCH:
        return _mapping_picker_state(entity_key)
    own = entity_scope.filter_choices(
        _scan_output_files(inp.match, tuple(inp.file_types)),
        entity_key, _entities_yaml_path(), fy=(fy or None),
    )
    choices = list(own) + [NONE_CHOICE]
    if own:
        return choices, own[0][1], ""
    if not entity_key:
        return choices, "", "Pick an entity first: only that entity's own files are offered here."
    for_fy = f" for FY {fy}" if fy else ""
    return choices, "", (
        f"No 26AS workbook for {entity_key}{for_fy} yet: run 26AS Convert on its PDF first "
        "(it only reads the PDF, it books nothing). Choose (none) to skip."
    )


def _mapping_picker_state(entity_key):
    """ITR-08: (choices, default value, message) for the ITR Workbook's mapping
    input. There is no upload: the default ("" = the entity's saved mapping) is
    resolved by the run itself, at run time, so it can never be older than the
    latest Review Mapping save. The message is the read-only line; other files
    are offered only as an override, and only this entity's own."""
    from agents import entity_scope  # noqa: PLC0415
    default = ("Saved mapping (default)", "")
    if not entity_key:
        return [default], "", "Pick an entity first: its saved mapping is used automatically."
    mdir = _config.data_root_dir() / "itr" / "mappings"
    canonical, overrides = entity_scope.mapping_files_for(entity_key, mdir)
    choices = [default] + [(p.name, str(p)) for p in overrides]
    if canonical is None:
        return choices, "", (
            f"No saved mapping for {entity_key} yet: the run starts cold and lists every "
            "account for review (use Review Mapping to save one).")
    n, saved = entity_scope.mapping_summary(canonical)
    return choices, "", f"Using saved mapping for {entity_key} ({n} tags, saved {saved})."


def _select_initial_value(skill, name):
    """What a select with a dynamic option source holds when the form opens
    (its first choice), or None."""
    for i in skill.inputs:
        if i.name == name and i.type == "select" and i.options_from:
            if i.options_from in _year_pick.FY_SOURCES:
                return _year_pick.source_default(i.options_from)
            ch = _resolve_options_from(i.options_from)
            return ch[0][1] if ch else None
    return None


def _entity_initial_value(skill, entity_name):
    """What the entity select holds when the form first opens (blank when it
    drives a book_from prefill, otherwise its first choice)."""
    book_sources = {i.book_from for i in skill.inputs
                    if i.type in ("file", "files") and i.book_from}
    if entity_name in book_sources:
        return None
    for i in skill.inputs:
        if i.name == entity_name and i.options_from:
            ch = _resolve_options_from(i.options_from)
            return ch[0][1] if ch else None
    return None


# Selects whose value says WHO or WHEN a run is for, not WHAT it was run on.
# They may lead a form (UI-15: Entity first) but must never name the output
# file, or every output would be called after the taxpayer / the year instead
# of after the statement or document.
_NAME_SKIP_OPTION_SOURCES = frozenset({"itr_entities", "itr_ay_years", "fy_years", "report_periods", "bank_parsers"})


def _cc_sort_runs() -> list[tuple[str, str]]:
    """UI-33: (label, path) for every CC-Sort run that has a
    Decrypted_PDFs_Correct folder, newest run first. A run without that folder
    is never offered. No runs (or no output dir) gives an empty list."""
    try:
        runs = sorted((d for d in _config.output_dir().glob("*-CC-Sort") if d.is_dir()),
                      key=lambda d: d.name, reverse=True)
    except Exception:
        return []
    out = []
    for d in runs:
        target = d / "Decrypted_PDFs_Correct"
        if target.is_dir():
            out.append((d.name, str(target)))
    return out


# Named folder sources for a directory input's `folders_from:` key.
_FOLDER_SOURCES = {"cc_sort_runs": _cc_sort_runs}


def _known_folders(source: str) -> list[tuple[str, str]]:
    fn = _FOLDER_SOURCES.get(source)
    return fn() if fn else []


def _refresh_folder_choice(source: str, current, auto=None):
    """Refresh the choices; the value is kept as it is when there is one (a typed
    or pasted path is never replaced), and is the newest run only when empty.

    ``auto`` is the path this box was last filled with by the app itself (UI-44).
    A value equal to it was never typed or chosen, so it follows the newest run;
    any other value (typed, pasted, browsed, or picked from the list) is kept."""
    choices = _known_folders(source)
    if current and (not auto or current != auto):
        return gr.update(choices=choices)
    return gr.update(choices=choices, value=(choices[0][1] if choices else None))


def _refresh_folder_tracked(source: str, current, auto):
    """(dropdown update, new auto-picked value) for the wired refresh."""
    upd = _refresh_folder_choice(source, current, auto)
    if "value" in upd:
        return upd, (upd["value"] or "")
    return upd, (auto or "")


def _newest_cc_sort_pdfs() -> str | None:
    """The newest CC-Sort run's Decrypted_PDFs_Correct folder (9f), or None."""
    runs = _cc_sort_runs()
    return runs[0][1] if runs else None


def _output_name_source(skill, input_map: dict[str, str]) -> str:
    """The input value an output file is named after.

    The first input, in skill.yaml declaration order, that has a value AND is
    consumed by the skill (referenced by a ``{inputs.<name>}`` token in
    run_args), skipping entity / assessment-year selects. Falls back to the
    first non-empty value of any input, then to "output", so nothing
    regresses to an empty name. Reordering a form therefore never changes
    which input names the output, only declaration order among the rest.
    """
    skip = {
        inp.name for inp in skill.inputs
        if inp.type == "select" and inp.options_from in _NAME_SKIP_OPTION_SOURCES
    }
    consumed = {
        inp.name for inp in skill.inputs
        if any(f"{{inputs.{inp.name}}}" in t for t in skill.run_args.values())
    }
    return next(
        (v for k, v in input_map.items() if v and k in consumed and k not in skip),
        next((v for k, v in input_map.items() if v and k not in skip),
             next((v for v in input_map.values() if v), "output")),
    )


def _options_from_itr_entities() -> list[tuple[str, str]]:
    """(label, entity_key) pairs from Data/itr/entities.yaml, for the ITR
    Workbook skill's `entity` dropdown (options_from: itr_entities).

    Backward-compat wrapper: the actual logic now lives in
    `_entity_book.entity_choices()` (Phase 5 core, 2026-07-30 handover),
    shared with the new book_from/fy_from prefill plumbing. Kept here so
    existing call sites (e.g. ui/tabs/itr_mapping_review.py's
    `_entity_choices()`) and the `options_from: "itr_entities"` resolver
    below keep working unchanged."""
    return _entity_book.entity_choices()


def _itr_year_option_label(meta: dict, fy: str) -> str:
    """The text shown for one year in the ITR year drop-down.

    The income year leads: "FY 2025-26 (AY 2026-27)" when the rules file names
    both its income year (fy) and its assessment year (ay). A file with no ay
    (a tax year under the Income-tax Act 2025) keeps its own year_label, and a
    file with neither falls back to the bare fy key. This is display text for
    the drop-down only: meta.year_label itself is read unchanged by the rules
    loader and so by the workbook's Rules sheet, Year cell and print title."""
    ay = meta.get("ay")
    if fy and ay:
        return "FY %s (AY %s)" % (fy, ay)
    return meta.get("year_label") or fy


def _options_from_itr_ay_years() -> list[tuple[str, str]]:
    """(year_label, year_key) pairs from the canonical (shipped) rules base
    and the Data/itr/rules overlay, for the ITR Workbook skill's `ay`
    dropdown (options_from: itr_ay_years). year_key is the canonical
    income-year key (e.g. "2025-26") used by rules.load_rules() and the
    hard-fail year-mismatch check in agent.py.

    2026-07-24 handover (ship canonical ITR rules inside App\\): scans base
    UNION overlay, deduped by meta.fy with the overlay winning on a
    collision, so the dropdown is populated from shipped rules even when
    Data\\itr\\rules is empty (the normal case)."""
    search_dirs = [_config.canonical_itr_rules_dir(), _config.data_root_dir() / "itr" / "rules"]
    try:
        from agents.yaml_cache import load_yaml_file
        pairs: dict[str, tuple[str, str]] = {}
        # Base first, overlay last -- overlay's entry overwrites on a
        # matching fy, so the overlay wins the dedup.
        for rules_dir in search_dirs:
            if not rules_dir.is_dir():
                continue
            for p in sorted(rules_dir.glob("tax_rules_*.yaml")):
                raw = load_yaml_file(p) or {}
                meta = raw.get("meta", {}) if isinstance(raw, dict) else {}
                fy = meta.get("fy")
                if fy:
                    pairs[fy] = (_itr_year_option_label(meta, fy), fy)
        # Newest year first (matches the plan's "default first option = live
        # filing year" convention).
        return sorted(pairs.values(), key=lambda pair: pair[1], reverse=True)
    except Exception:
        return []

# Selects whose value says WHO or WHEN a run is for, not WHAT it was run on.
# They may lead a form (UI-15: Entity first) but must never name the output
# file, or every output would be called after the taxpayer / the year instead
# of after the statement or document.
_NAME_SKIP_OPTION_SOURCES = frozenset({"itr_entities", "itr_ay_years", "fy_years", "report_periods", "bank_parsers"})


def _output_name_source(skill, input_map: dict[str, str]) -> str:
    """The input value an output file is named after.

    The first input, in skill.yaml declaration order, that has a value AND is
    consumed by the skill (referenced by a ``{inputs.<name>}`` token in
    run_args), skipping entity / assessment-year selects. Falls back to the
    first non-empty value of any input, then to "output", so nothing
    regresses to an empty name. Reordering a form therefore never changes
    which input names the output, only declaration order among the rest.
    """
    skip = {
        inp.name for inp in skill.inputs
        if inp.type == "select" and inp.options_from in _NAME_SKIP_OPTION_SOURCES
    }
    consumed = {
        inp.name for inp in skill.inputs
        if any(f"{{inputs.{inp.name}}}" in t for t in skill.run_args.values())
    }
    return next(
        (v for k, v in input_map.items() if v and k in consumed and k not in skip),
        next((v for k, v in input_map.items() if v and k not in skip),
             next((v for v in input_map.values() if v), "output")),
    )



def _report_period_options() -> list[str]:
    """FY / quarter / custom choices for a `period` select (options_from:
    report_periods). Computed from today, so it never goes stale each April."""
    from agents.period_picker import period_options
    return period_options()


def _options_from_banks() -> list[tuple[str, str]]:
    """(display_name, display_name) pairs from agents.banks.discover(), for
    the GnuCash Import Pipeline skill's `bank` dropdown (options_from:
    "banks"). Mirrors dispatch's own source of truth (agent.py matches on
    BankInfo.display_name) so the dropdown and the dispatch/guard can never
    diverge again — the whole point of this option source. Discovery order
    is alphabetical by display_name; "Other Bank (CSV)" (the generic LLM-
    normalised path, not a registered bank) is appended last. Imported
    lazily to avoid import cycles, matching the ITR resolvers' pattern."""
    from agents import banks
    try:
        pairs = [(b.display_name, b.display_name) for b in banks.discover()]
    except Exception:
        return []
    pairs.append(("Other Bank (CSV)", "Other Bank (CSV)"))
    return pairs


def _options_from_bank_parsers() -> list[tuple[str, str]]:
    """(display_name, bank_key) pairs from agents.banks.discover(), for the Bank
    Skills tab's `bank` dropdown (options_from: "bank_parsers"). Unlike
    "banks" it offers only registered parsers (no "Other Bank (CSV)")."""
    from agents import banks
    try:
        return [(b.display_name, b.bank_key) for b in banks.discover()]
    except Exception:
        return []


def bank_statement_hint(bank_key: str | None) -> str:
    """The hint for one bank's statement upload: that bank's own `help.accepts`
    (its first help input is its statement input). "" when unknown."""
    if not bank_key:
        return ""
    try:
        from agents import banks, registry
        info = banks.get(str(bank_key))
        skill = registry.get(info.skill_name) if info else None
        if skill and skill.help and skill.help.inputs:
            return skill.help.inputs[0].accepts or ""
    except Exception:
        return ""
    return ""


def input_visible(inp, values_by_name: dict) -> bool:
    """False when `inp` declares visible_when "<input>=<value>" and the named
    input holds a different value. Compared as trimmed, case-folded text."""
    cond = getattr(inp, "visible_when", "") or ""
    if not cond:
        return True
    name, _, want = cond.partition("=")
    have = values_by_name.get(name.strip())
    return str(have or "").strip().casefold() == want.strip().casefold()


# Named dynamic option sources for SkillInput.options_from. Keyed by the
# string used in skill.yaml (`options_from: <key>`); each resolver returns
# (label, value) pairs. Add an entry here whenever a new skill needs a
# dropdown driven by a data file rather than a static `options:` list.
_OPTIONS_FROM_RESOLVERS = {
    "itr_entities": _options_from_itr_entities,
    "itr_ay_years": _options_from_itr_ay_years,
    "banks": _options_from_banks,
    "bank_parsers": _options_from_bank_parsers,
    "report_periods": lambda: [(o, o) for o in _report_period_options()],
    # UI-58: the one shared year list (agents.period_picker.fy_choices), see ui/tabs/_year_pick.py.
    "fy_years": lambda: _year_pick.source_pairs("fy_years"),
    "fy_years_closed": lambda: _year_pick.source_pairs("fy_years_closed"),
    "intercompany_periods": lambda: _year_pick.source_pairs("intercompany_periods"),
}


def _options_from_bank_accounts(book, bank) -> list[tuple[str, str]]:
    """Postable accounts at ``bank`` in ``book`` (IMP-08); value is the full path."""
    try:
        from agents.skill_gnucash_pipeline.agent import postable_bank_accounts
        return [(p, p) for p in postable_bank_accounts(str(book or ""), str(bank or ""))]
    except Exception:
        return []


def _options_from_expense_accounts(book) -> list[tuple[str, str]]:
    """Postable EXPENSE accounts in ``book`` (KRC-01); hidden/placeholder
    accounts are never offered. Value is the full path."""
    try:
        from agents.gnucash_accounts import load_accounts, postable_accounts
        accts = postable_accounts(load_accounts(str(book or "")))
        return sorted((a.path, a.path) for a in accts if str(a.type).upper() == "EXPENSE")
    except Exception:
        return []


_DEPENDENT_RESOLVERS = {"bank_accounts": _options_from_bank_accounts,
                        "expense_accounts": _options_from_expense_accounts}


def _resolve_dependent_options(key: str, *vals) -> list[tuple[str, str]]:
    resolver = _DEPENDENT_RESOLVERS.get(key)
    return resolver(*vals) if resolver else []


def _resolve_options_from(key: str) -> list[tuple[str, str]]:
    resolver = _OPTIONS_FROM_RESOLVERS.get(key)
    if resolver is None:
        return []
    return resolver()


def _scan_parser_files() -> list[tuple[str, str]]:
    """(label, path) pairs of the project's embedded parsers for a 'parser_file'
    picker. Label is 'skill_dir / filename'; value is the full path. Used by the
    Parser Generator tab so 'Fix' can pick a known parser instead of typing it.
    """
    try:
        from agents.registry import discover_parser_scripts
    except Exception:
        return []
    pairs = []
    for p in discover_parser_scripts():
        skill_dir = p.parent.parent.name
        pairs.append((f"{skill_dir} / {p.name}", str(p)))
    return pairs


def _refresh_models(*, use_cache: bool = False, allow_probe: bool = True) -> list[tuple[str, str]]:
    """Return (display_label, raw_name) pairs with capability badges.

    Display labels look like 'gemma4:12b (tools)' or 'llama3.2:3b (text-only)'.
    The *value* sent to the runner is the plain model name.

    With ``allow_probe=False`` this never touches the network: an endpoint the
    background prime has not answered for yet yields the configured default
    model alone, and — importantly — that guess is NOT cached, so the deferred
    load event still replaces it with the real list. This is the startup path;
    see wire_deferred_model_loads.
    """
    global _choices_cache, _choices_key
    if use_cache and _cache_valid():
        return list(_choices_cache)
    cfg = _config.load_portable_config()
    endpoints = cfg.get("endpoints") or {}
    active = cfg.get("active_endpoint", "")
    ep = endpoints.get(active) or {}

    if allow_probe:
        choices = _health.get_model_choices(ep)
    else:
        known = _health.get_model_choices_if_known(ep)
        if known is None:
            fallback = _config.default_model_for(ep, cfg)
            return [(fallback, fallback)] if fallback else []
        choices = known

    _choices_key = (active, ep.get("provider"), (ep.get("base_url") or "").rstrip("/"))
    if choices:
        _choices_cache = choices
        return list(_choices_cache)
    fallback = _config.default_model_for(ep, cfg)
    _choices_cache = [(fallback, fallback)] if fallback else []
    return list(_choices_cache)


# ---------------------------------------------------------------------------
# Deferred model-dropdown fill
# ---------------------------------------------------------------------------
#
# Every LLM skill tab has a Model dropdown, and every one of them wants the
# same list. Building them all at construction time meant the first tab paid
# for a full endpoint probe and the rest waited on it — seconds spent before
# the window existed. Instead each tab registers its dropdown here, and
# webui.build_app attaches ONE Blocks.load that fills them all once the
# browser connects, by which time the background prime has usually answered.

_deferred_model_dropdowns: list = []
# SEC-32: the "this model runs on the internet" lines under those dropdowns.
# Kept apart so the load event's outputs are the dropdowns first, then these.
_deferred_model_notices: list = []
# How the notices learn that Settings switched, saved or deleted an endpoint:
# Settings gives each of these gr.State parts a new value, and the notices listen.
# One for the page and one for each group that is built later. They cannot share
# one: when a later group is drawn, Gradio's page replaces the listeners that other
# groups have on the same outer part. (A tab's own select event would not do: it
# does not fire for an inner tab that is reached again through its outer tab.)
_endpoint_signals: list = []
_page_signal: list = []


def new_endpoint_signal():
    signal = gr.State(0)
    _endpoint_signals.append(signal)
    return signal


def endpoint_signals() -> list:
    """All signals of this page, for the Settings events that raise them."""
    if not _page_signal:
        _page_signal.append(new_endpoint_signal())
    return list(_endpoint_signals)


def _llm_params():
    try:
        from agents import llm_model_params
    except ImportError:  # run from inside src/agents
        import llm_model_params  # type: ignore[no-redef]
    return llm_model_params


def _model_notice_text(model) -> str:
    """SEC-32: the sentence for the ACTIVE endpoint and the model in the box.
    Reads the config only; never touches the network."""
    cfg = _config.load_portable_config()
    ep = (cfg.get("endpoints") or {}).get(cfg.get("active_endpoint", "")) or {}
    return _llm_params().run_screen_notice(
        ep.get("base_url") or "", model if isinstance(model, str) else "")


def _model_notice_text_for(ep: dict, model) -> str:
    return _llm_params().run_screen_notice(
        (ep or {}).get("base_url") or "", model if isinstance(model, str) else "")


def _on_model_notice(model):
    return gr.update(value=_model_notice_text(model))


def reset_deferred_model_dropdowns() -> None:
    """Drop registrations from a previous build_app().

    build_app is called more than once in a process (the test suite builds it
    repeatedly), and components from a torn-down Blocks must never be wired
    into the next one.
    """
    _deferred_model_dropdowns.clear()
    _deferred_model_notices.clear()
    _endpoint_signals.clear()
    _page_signal.clear()


def wire_deferred_model_loads(app) -> None:
    """Attach the one load event that fills every registered Model dropdown."""
    dropdowns = list(_deferred_model_dropdowns)
    if not dropdowns:
        return
    notices = list(_deferred_model_notices)

    def _fill():
        # allow_probe stays True here: this runs on a request thread after the
        # UI is up, and if the prime thread has already finished it is a cache
        # read anyway.
        choices = _refresh_models()
        value = _default_model_value(choices)
        update = gr.update(choices=choices, value=value)
        if notices:
            note = _on_model_notice(value)
            return [update] * len(dropdowns) + [note] * len(notices)
        return update if len(dropdowns) == 1 else [update] * len(dropdowns)

    app.load(fn=_fill, inputs=None, outputs=dropdowns + notices)

    wire_model_focus(dropdowns, _page_signal[0] if _page_signal else None)


def _on_model_focus(current):
    # UI-49: after an endpoint switch the list is stale; opening a dropdown
    # re-reads it for the ACTIVE endpoint (cached per endpoint, so cheap).
    choices = _refresh_models(use_cache=True)
    values = [v for _, v in choices]
    value = current if current in values else _default_model_value(choices)
    return gr.update(choices=choices, value=value)


def _on_model_focus_notice(current):
    # The same refresh, and the notice for the endpoint that is active now.
    upd = _on_model_focus(current)
    return upd, _on_model_notice(upd.get("value") if isinstance(upd, dict) else current)


def wire_model_focus(dropdowns, signal=None) -> None:
    """UI-49 focus refresh for each dropdown (also used by lazily built groups).
    A dropdown that has a SEC-32 notice beside it refreshes the notice in the
    same event, and the notice listens to ``signal`` (see _endpoint_signals)."""
    for _dd in dropdowns:
        if hasattr(_dd, "focus"):
            _note = getattr(_dd, "_sec32_notice", None)
            if _note is None:
                _dd.focus(fn=_on_model_focus, inputs=_dd, outputs=_dd)
            else:
                _dd.focus(fn=_on_model_focus_notice, inputs=_dd, outputs=[_dd, _note])
                if signal is not None:
                    signal.change(fn=_on_model_notice, inputs=_dd, outputs=_note)


# PERF-04 C2: a tab group built AFTER the page loaded cannot be filled by the
# one page-load event (its dropdowns did not exist yet, and a component made
# inside a gr.render cannot be an output outside it). While such a group builds
# it runs inside lazy_group_scope(): each LLM Model dropdown is then created
# already holding the real list, and is collected here instead of in the
# page-wide registry (which would leak one entry per page load).
_lazy_dropdowns: contextvars.ContextVar = contextvars.ContextVar(
    "pa_lazy_dropdowns", default=None)


@contextlib.contextmanager
def lazy_group_scope():
    sink: list = []
    token = _lazy_dropdowns.set(sink)
    try:
        yield sink
    finally:
        _lazy_dropdowns.reset(token)


_LOADING_MODELS_LABEL = "Loading models…"


def _startup_model_choices() -> tuple[list[tuple[str, str]], str | None]:
    """(choices, value) for a Model dropdown that has not been filled yet.

    The real list arrives on the deferred load (wire_deferred_model_loads),
    anywhere from ~0.1s to ~2s later. What sat there in the meantime was a
    *guess* — the configured default model, drawn exactly like a confirmed one
    and with no badge — which then silently swapped for the real entry. That
    swap is the flicker: same slot, different text, no explanation for it.

    Seed instead with one entry that says what is actually going on. Its VALUE
    is still the configured default, so a Run fired inside that window submits
    precisely what it does today; only the LABEL stops claiming to be settled.
    Keeping it a single non-empty choice also keeps the control the same width
    and height across the swap.

    Once the shared choices cache holds real data (a second tab, or any point
    after the first fill), that is used directly — there is nothing to wait for.
    """
    known = _refresh_models(use_cache=True, allow_probe=False)
    # _refresh_models only populates _choices_cache when it has REAL choices;
    # the default-model guess is deliberately returned uncached so the deferred
    # load still replaces it. So a non-None cache here means "confirmed".
    if _cache_valid():
        return known, _default_model_value(known)
    fallback = known[0][1] if known else ""
    return [(_LOADING_MODELS_LABEL, fallback)], fallback


def _default_model_value(choices: list[tuple[str, str]]):
    """Pre-select the configured default model when it is among the available
    models, so a fresh tab defaults to the config.yaml `default_model` knob
    rather than whatever model happens to be listed first."""
    if not choices:
        return None
    cfg = _config.load_portable_config()
    ep = (cfg.get("endpoints") or {}).get(cfg.get("active_endpoint", "")) or {}
    want = _health.bare_model_name(_config.default_model_for(ep, cfg) or "")
    values = [v for _, v in choices]
    return want if want in values else choices[0][1]


def _check_native_binaries(skill: SkillInfo) -> str | None:
    """Return an error string if required native binaries are missing, else None.

    PATH injection (ensure_native_path()) runs for EVERY skill unconditionally,
    regardless of what it declares in skill.yaml — a skill that shells out to a
    native binary without declaring it must still get the vendored copy ahead
    of any system-installed one on PATH (see the 26AS/Xpdf incident this
    guards against). Only the "missing binaries" error reporting below stays
    gated on the skill's declared `needed` list.
    """
    from .. import _native
    status = _native.ensure_native_path()

    needed = skill.requires.native_binaries
    if not needed:
        return None
    if status.ok:
        return None

    missing = []
    if "tesseract" in needed and status.tesseract_exe is None:
        missing.append("Tesseract OCR")
    if "poppler" in needed and (status.pdftoppm_exe is None or status.pdftotext_exe is None):
        missing.append("Poppler (pdftoppm/pdftotext)")
    if "qpdf" in needed and status.qpdf_exe is None:
        missing.append("qpdf")
    if missing:
        return (
            f"Error: this build is missing native binaries — {', '.join(missing)}. "
            "Run: python bundling\\refresh_binaries.py and rebuild."
        )
    return None


def _check_external_tools(skill: SkillInfo) -> str | None:
    """Return an error string if required external tools are missing, else None."""
    import shutil
    missing = [t for t in skill.requires.external_tools if shutil.which(t) is None]
    if missing:
        return (
            f"Error: required external tool(s) not found on PATH — {', '.join(missing)}. "
            "Install them and ensure they are accessible."
        )
    return None


# ---------------------------------------------------------------------------
# RAG colouring for run-status output.
#
# Wraps status lines in coloured <div> blocks so the result panel makes
# success / warning / error states obvious at a glance (green / amber / red).
# Only lines that clearly signal a state are recoloured; ordinary progress
# lines and the agent reply keep the default colour. Applied to every skill
# tab via add()/tick() in the run handler.
# ---------------------------------------------------------------------------

_OK_BLOCK_RX = re.compile(
    r"\b(?:issues?|incomplete|not|cannot|unable|fail(?:s|ed|ure|ures)?|errors?|"
    r"red\s+flag|without)\b|n't\b",
    re.IGNORECASE,
)
_OK_WORD_RX = re.compile(r"\bcomplete(?:d)?\b|\ball balanced\b", re.IGNORECASE)


def _is_success_line(s: str, low: str) -> bool:
    """UI-32: a line is green only when it really reports success.

    Whole words only (so "incomplete" never matches "complete"), and any
    wording of failure, doubt or a count of issues vetoes the green box.
    """
    if _OK_BLOCK_RX.search(s) or "⛔" in s or "⚠" in s:
        return False
    if (s.startswith("### Done") or s.startswith("### ✓") or s.startswith("✓")
            or low.startswith("ok —") or low.startswith("ok -")):
        return True
    return bool(_OK_WORD_RX.search(s))


_ATTENTION_RX = re.compile(
    r"red\s+flag|\bfail(?:s|ed|ure|ures)?\b|\bmissing statements?\b", re.IGNORECASE)
# AUD-22: the wordings skills use for a failed check besides "fail". Capital words are matched
# case-sensitive (so "Error rate" and "0 errors" stay quiet); counts only when above zero.
_ATTENTION_CAPS_RX = re.compile(
    r"\b(?:ERRORS?|MISMATCH(?:ES|\(ES\))?|DIFFERS|FAILED|FAILURES?|BLOCKED-FOR-REVIEW|"
    r"UNREADABLE|OUT OF BALANCE|ISSUES|CONFLICTS?|REFUSED|STATEMENT DISAGREES|IMPORT BLOCKED|"
    r"NOT BOOKED|UNMATCHED BILL|DID NOT SETTLE|DOES NOT TIE|does NOT match|APPORTION OFF|are EXCLUDED|"
    r"NOT (?:TIED|POSTED|SETTLED|complete|clean|written|run))\b|"
    r"\bNOT CHECKED\b(?!\s*\(return not supplied\)|\s+YET\b)|"
    r"CONFLICT\(S\)|NOT filing-ready|DO NOT FILE|MUST be reviewed before filing|NOT INCLUDED|"
    "[\u274c\U0001f534]")
# a count above zero, before or after the word; "0.50" is not a zero
_ATTENTION_COUNT_RX = re.compile(
    r"(?<![\d.,])[1-9](?:[\d,]*\d)?\s+(?:[A-Za-z]\w*\s+)?"
    r"(?:mismatch(?:es|\(es\))?|differences?|errors?|failures?|conflicts?|out of balance)\b|"
    r"(?<!OCR )\b(?:errors?|mismatch(?:es|\(es\))?|failures?|conflicts?|out of balance|unreconciled)"
    r"\s*[:=]?\s*(?=[\d.,]*[1-9])\d|"
    r"\bmismatch(?:es|\(es\))?\s*[:=]\s*(?!none\b|no\b)[A-Za-z]",
    re.IGNORECASE)
_ATTENTION_PHRASE_RX = re.compile(
    r"reconciliation variance|could not be matched to a bank credit|did not reconcile|did not tie|"
    r"tie-out skipped|NOT a clean run|could not be (?:read|checked)|"
    r"completed with (?:[1-9]\d* issue|warnings|items to review)|"
    r"s\.194T reconciliation \([^)]*\): (?!MATCH\b)", re.IGNORECASE)
# "0 failed", "0 errors", "Out of balance: 0", "errors: 0" are TRUE zero counts, not failures
# ("0.50" and "5,000.0 failed" are not zeros).
_ZERO_COUNT_RX = re.compile(
    r"(?<![\d.,])0\s+(?:of\s+\d+\s+|(?:[A-Za-z]\w*\s+){0,2})"
    r"(?:fail\w*|errors?|mismatch(?:es|\(es\))?|differences?|conflicts?|out of balance)\b(?!\s*[:=])|"
    r"\b(?:errors?|mismatch(?:es|\(es\))?|failed|failures?|conflicts?|out of balance)\s*[:=]\s*0(?:\.0+)?(?![.,]?\d)",
    re.IGNORECASE)
# the skill's own number in "completed with N issue(s)" / "NOT complete: N open item(s)"
_OWN_COUNT_RX = re.compile(
    r"completed with (\d+) issue|NOT complete:\s*(\d+) open item", re.IGNORECASE)
_ATTENTION_HEAD = "### Needs your attention"


def _failed_check(line) -> bool:
    """AUD-22: the ONE rule. True when a line of a skill's reply reports a failed check."""
    t = str(line or "").strip().lstrip("#*-> ").strip()
    if _ERROR_RX.match(t):
        return True
    t = _ZERO_COUNT_RX.sub(" ", t)
    return bool(_ATTENTION_RX.search(t) or _ATTENTION_CAPS_RX.search(t)
                or _ATTENTION_COUNT_RX.search(t) or _ATTENTION_PHRASE_RX.search(t))


def _attention_count(reply) -> int:
    """UI-41 / AUD-22: how many distinct lines of a skill's reply need the user first (RED FLAG,
    FAIL, a failed check, a missing statement). The lines stay where the skill put them. A reply
    that opens with Stopped. / ERROR counts too, even when an output file exists. Where a caught
    line carries the skill's own count ("completed with 3 issue(s)"), the larger number wins."""
    seen = set()
    first = ""
    own = 0
    for ln in str(reply or "").splitlines():
        t = ln.strip().lstrip("#*-> ").strip()
        if t and not first:
            first = t
        if t and _failed_check(t):
            seen.add(t.lower())
            for m in _OWN_COUNT_RX.finditer(t):
                own = max(own, int(m.group(1) or m.group(2)))
    if first and _STOP_RX.match(first):
        seen.add(first.lower())
    return max(len(seen), own)


def _done_heading(reply) -> str:
    """The heading over a finished run. A reply with a RED FLAG / FAIL / missing statement never
    opens with a success line: it says so once and the reply, which carries those lines first,
    follows. Otherwise the plain 'Done'."""
    n = _attention_count(reply)
    if n:
        return f"{_ATTENTION_HEAD} - {n} item(s) below need a decision before you use the output"
    return "### Done"


def _colorize_status(md: str) -> str:
    # Each box is followed by a blank line: a raw HTML block runs to the next
    # blank line in Markdown, so without it every following line (bullets,
    # tables) is swallowed into the block and collapses into one paragraph.
    out: list[str] = []
    for ln in md.split("\n"):
        s = ln.strip()
        low = s.lower()
        if not s:
            out.append(ln)
            continue
        if low.startswith("error:") or low.startswith("security error:"):
            out.append(f'<div class="rag-error">⛔ {s}</div>\n')
        elif low.startswith("warning:"):
            out.append(f'<div class="rag-warn">⚠️ {s[len("warning:"):].strip()}</div>\n')
        elif s.startswith(_ATTENTION_HEAD):
            out.append(f'<div class="rag-warn">⚠️ {s.lstrip("#").strip()}</div>\n')
        elif "**cancelled**" in low or low.startswith("cancelled"):
            out.append(f'<div class="rag-warn">{s.replace("**", "")}</div>\n')
        elif _is_success_line(s, low):
            txt = s.lstrip("#").replace("**", "").strip()
            if txt.startswith("✓"):
                txt = txt[1:].strip()
            out.append(f'<div class="rag-ok">✅ {txt}</div>\n')
        else:
            out.append(ln)
    return "\n".join(out)


# ---------------------------------------------------------------------------
# Generic run handler (generator — yields (markdown, download_update) tuples).
# ---------------------------------------------------------------------------

def _is_pacing_event(event) -> bool:
    """AI pacing notes ride the same progress stream as step lines; llm_pacing prefixes them."""
    if not isinstance(event, dict):
        return False
    return str(event.get("snippet", "")).startswith("pacing:")


def _note_direct_event(latest: dict, event, line: str) -> None:
    """UI-45: keep the STEP line and the PACING line apart. A pacing note sits under the step
    line and never replaces it; a new step line clears the (now stale) pacing note."""
    if _is_pacing_event(event):
        latest["pacing"] = line
    else:
        latest["line"] = line
        latest["pacing"] = ""


def _direct_panel_text(elapsed: int, latest: dict, stopping: bool = False) -> str:
    """The direct-mode Running panel: elapsed time, newest step line, pacing note under it.
    After Stop it says so at once."""
    if stopping:
        text = (f"**Stopping...** — finishing the current step ({elapsed}s elapsed); "
                "nothing more will be written")
    else:
        text = f"**Running** — still working ({elapsed}s elapsed)"
    if latest.get("line"):
        text += "\n\n" + latest["line"]
    if latest.get("pacing"):
        text += "\n\n" + latest["pacing"]
    return text


def _stage_extra_outputs(skill, agent_reply, run_dir=None, heading=None, record=None) -> dict | None:
    """UI-24: the extra files (e.g. journal CSVs) THIS run reports writing.

    Returns None when the skill declares no `output.extra_outputs`. Otherwise
    {"block": markdown for the Done panel, "updates": one DownloadButton
    update per declared extra, "paths": the saved paths for the copy box}.

    Only files the skill itself reported through its structured reply
    (agents.outputs.ReplyWithOutputs) are considered: a folder is never
    scanned for the latest *.csv, so a file left by an earlier run can never
    be offered. Same containment and staging as the main file: the path must
    resolve inside output_dir(), and only a COPY in download_staging_dir() is
    served -- Gradio's allowed paths are not widened.

    UI-28: a directory-output skill passes `run_dir` (this run's folder). A
    reported file must then resolve INSIDE that folder, so a button can never
    serve a file from a different run. `heading` overrides the panel title."""
    declared = tuple(getattr(skill.output, "extra_outputs", ()) or ())
    if not declared:
        return None
    reported = {e.get("key"): e for e in (getattr(agent_reply, "extra_outputs", ()) or ())}
    off = lambda: gr.update(interactive=False, value=None)  # noqa: E731
    written: list[str] = []
    not_written: list[str] = []
    updates: list = []
    paths: list[str] = []
    try:
        root = _config.output_dir().resolve()
    except Exception:
        root = None
    run_root = Path(run_dir).resolve() if run_dir is not None else None
    title = heading or "Journals to import into GnuCash"
    for x in declared:
        e = reported.get(x.key) or {}
        p = e.get("path")
        # H35-21: a note on a WRITTEN file (e.g. "already in the book - do not
        # import") is shown right next to that file and its button.
        tail = f" -- {e['note']}" if (p and e.get("note")) else ""
        if not p:
            not_written.append(f"- **{x.label}:** not written. "
                               f"{e.get('note') or 'This run did not report writing it.'}")
            updates.append(off())
            continue
        try:
            rp = Path(p).resolve()
            if run_root is not None and not rp.is_relative_to(run_root):
                not_written.append(f"- **{x.label}:** the run reported a file outside this run's "
                                   "folder, so it is not offered.")
                updates.append(off())
            elif not rp.is_file():
                not_written.append(f"- **{x.label}:** the run reported {rp} but no such file exists, "
                                   "so it is not offered.")
                updates.append(off())
            elif root is None or not rp.is_relative_to(root):
                written.append(f"- **{x.label}:** {rp} (saved outside the outputs folder, "
                               f"so there is no download button for it){tail}")
                paths.append(str(rp))
                updates.append(off())
            else:
                served = _config.download_staging_dir() / rp.name
                shutil.copy2(rp, served)
                if record is not None:
                    record(served)
                written.append(f"- **{x.label}:** {rp}{tail}")
                paths.append(str(rp))
                updates.append(gr.update(value=str(served.resolve()), interactive=True))
        except Exception as ex:  # noqa: BLE001
            not_written.append(f"- **{x.label}:** could not be staged for download ({ex}).")
            updates.append(off())
    if not written:
        first = not_written[0].split("not written. ", 1)[-1] if not_written else ""
        block = (f"**{title}:** none written. " + first).strip()
    else:
        block = f"**{title}**\n\n" + "\n".join(written + not_written)
    return {"block": block, "updates": updates, "paths": paths}


_RUN_TEMP_MADE: set[str] = set()


def make_run_temp(prefix: str) -> Path:
    """BNK-14: a folder in the temp folder for one run, remembered so that
    remove_run_temp() will take away this folder and nothing else."""
    folder = Path(tempfile.mkdtemp(prefix=prefix))
    _RUN_TEMP_MADE.add(str(folder.resolve()))
    return folder


def remove_run_temp(folders) -> None:
    """BNK-14: remove the staging folders a run made in the temp folder (the
    copies of the uploaded statements, the run's work folder). Called when the
    run ends: success, failure, stop, or the page closing the stream.

    Only a folder made by make_run_temp() is touched. A path the user picked,
    or anything else, is refused, however it is spelled. Never raises, so it
    cannot hide the run's own result or error. Safe to call twice or with None."""
    for folder in list(folders or ()):
        try:
            f = Path(folder)
            key = str(f.resolve())
            if key not in _RUN_TEMP_MADE or f.is_symlink() or not f.is_dir():
                continue
            for _ in range(5):
                shutil.rmtree(f, ignore_errors=True)
                if not f.exists():
                    break
                time.sleep(0.2)
            if not f.exists():
                _RUN_TEMP_MADE.discard(key)
        except Exception:  # noqa: BLE001
            continue


def _served_entry(path) -> tuple:
    """BNK-14: a staged download copy, with the size and time it had when this
    handler wrote it, so it is later removed only if it is still THAT copy."""
    p = Path(path)
    st = p.stat()
    return (p, st.st_size, st.st_mtime_ns)


def remove_served_copies(entries: list) -> None:
    """BNK-14: remove the download copies a handler staged for its previous run.

    Only entries this handler recorded, only a file directly inside the
    download staging folder, and only if it is still the copy that was written
    (a same-named file another tab staged later is left alone). Never raises;
    the list is emptied either way."""
    pending = list(entries)
    entries.clear()
    staging = getattr(_config, "_DOWNLOAD_STAGING_DIR", None)
    if staging is None:
        return
    try:
        root = Path(staging).resolve()
    except Exception:  # noqa: BLE001
        return
    for p, size, mtime in pending:
        try:
            p = Path(p)
            if p.is_symlink() or not p.is_file() or p.resolve().parent != root:
                continue
            st = p.stat()
            if (st.st_size, st.st_mtime_ns) != (size, mtime):
                continue
            p.unlink()
        except Exception:  # noqa: BLE001
            continue


# The forms the skills really use (src/agents): Year-End Close "Stopped. ..."; "ERROR: ..." (most
# skills), "ERROR - title: ..." (bank_common), "ERROR loading CSV ..." (csv analyzer), "Error processing
# <file>: ..." (HDFC), "Error: ..." (parser generator). Case-sensitive, so a normal line such as
# "Stopped cheque charges: 2" or "Error rate: 0" never matches.
_STOP_RX = re.compile(r"^Stopped\. ")
_ERROR_RX = re.compile(r"^(ERROR\b|Error: |Error processing )")


def _reply_outcome(reply):
    """UI-54: (result, why) when a skill's own reply says the run stopped, failed or needs the
    user; None when it says nothing of the kind. Stopped / ERROR lines win over attention."""
    lines = [ln.strip().lstrip("#*-> ").strip() for ln in str(reply or "").splitlines()]
    first = next((ln for ln in lines if ln), "")      # a skill that stops or fails says so first
    if _STOP_RX.match(first):
        return "stopped", first
    if _ERROR_RX.match(first):
        return "failed", first
    if _attention_count(reply):
        for ln in lines:
            if ln and _failed_check(ln):
                return "attention", ln
    return None


def _first_line(text) -> str:
    for ln in str(text or "").splitlines():
        t = ln.strip().lstrip("#*-> ").strip()
        if t:
            return t
    return ""


_TAG_RX = re.compile(r"<[^>]+>")


def _problem_line(text, kinds) -> str:
    """The LAST error ("error") or warning ("warn") line of a status text, as plain text. The
    status is the whole run log so far and _colorize_status has already turned these lines into
    rag-error / rag-warn boxes, so the reason a run ended is the last such line."""
    for ln in reversed(str(text or "").splitlines()):
        raw = ln.strip()
        plain = _TAG_RX.sub("", raw).strip().lstrip("#*-> ").strip()
        plain = re.sub(r"^[^\w(\[]+", "", plain).strip()
        low = plain.lower()
        if "error" in kinds and ('class="rag-error"' in raw or low.startswith(("error:", "security error:"))):
            return plain
        if "warn" in kinds and ('class="rag-warn"' in raw or low.startswith("warning:")):
            return plain
    return ""


def _run_outcome(state: dict, final_text) -> tuple[str, str]:
    """UI-54: classify how a run ended, from what the handler noted in `state` and the last status
    it yielded. Pure; the explicit notes (exception, cancelled, withheld) win."""
    override = state.get("override")
    if not state.get("completed"):
        if override and override[0] in ("cancelled", "failed"):   # a crash is a failure, a closed page is not
            return override
        return "interrupted", "The page was closed or the run was cut off before it finished."
    if override:
        return override
    if not state.get("started"):
        # the status text is the whole log so far; the reason is its last Warning/Error line
        why = (_problem_line(final_text, ("error", "warn")) or _first_line(final_text))
        return "refused", re.sub(r"^(warning|error|security error):\s*", "", why, flags=re.I)
    from_reply = _reply_outcome(state.get("reply"))
    if from_reply:
        return from_reply
    if state.get("nothing_to_deliver"):     # UI-62: no file on purpose
        return "ok", _first_line(state.get("reply")).replace("**", "")
    if state.get("no_output"):
        return "failed", _first_line(state.get("reply")) or "No output was produced."
    problem = "" if state.get("delivered") else _problem_line(final_text, ("error",))
    if problem:
        return "failed", problem
    return "ok", ""


def _record_run(skill, state: dict, final_text) -> None:
    """UI-54: write the one-line history record. Never raises, never changes the run."""
    try:
        if not _runhistory.ENABLED:
            return
        result, why = _run_outcome(state, final_text)
        input_map = state.get("input_map") or {}
        secrets = list(state.get("secrets") or [
            str(input_map.get(i.name) or "") for i in skill.inputs
            if getattr(i, "type", "") == "password"])
        why = _runlog.redact(why, secrets)
        entity, year = _runhistory.scope_from_inputs(skill, input_map)
        lp = state.get("log_path")
        op = state.get("out_path")
        out = ""
        try:
            if (op is not None and not state.get("nothing_to_deliver") and Path(op).exists()
                    and result in ("ok", "attention", "stopped", "not_ready")):
                out = Path(op).name
        except OSError:
            out = ""
        t0 = state.get("t0")
        _runhistory.append(_runhistory.make_record(
            run=Path(lp).stem if lp else "", skill=skill.name, entity=entity, year=year,
            result=result, why=why, secs=(time.monotonic() - t0) if t0 else 0,
            log=Path(lp).name if lp and Path(lp).exists() else "", out=out))
    except Exception:  # noqa: BLE001 -- the history must never be what breaks a run
        pass


def _end_run(skill, state: dict, last) -> None:
    """The one place a run ends, for both run wrappers: success, error, cancel and
    GeneratorExit all come here from their `finally`. Order matters and is kept:
    drop the legacy config copy, remove the run's temp folders, then write the
    history record (UI-54)."""
    _config.discard_legacy_config(state.get("legacy_cfg"))
    remove_run_temp(state.get("temp_dirs"))
    _record_run(skill, state, last)


def _make_run_handler(skill: SkillInfo):
    """
    Return a Gradio-compatible generator function that runs the skill.

    The returned function's signature matches the generic tab's input
    components: (file_or_dir, *text_inputs, model_choice). A skill that
    declares output.extra_outputs gets len(extra_outputs)+1 further outputs
    (one DownloadButton each, then the saved-path box).
    """

    served_copies: list = []     # BNK-14: this handler's own download copies

    def _record_served(path) -> None:
        try:
            served_copies.append(_served_entry(path))
        except Exception:  # noqa: BLE001
            pass

    def _step_validate(run):
        add = run.add
        input_values = run.input_values
        state = run.state
        # -- Step 1: validate inputs --
        # Clear any saved-path text left over from a prior run on this tab.
        yield add("**Validating inputs…**"), gr.update(interactive=False, value=None), gr.update(value="")

        # Map positional args back to skill input names.
        input_map: dict[str, str] = {}
        state["input_map"] = input_map      # UI-54: filled as the form is read
        _raw_by_name = {d.name: (input_values[k] if k < len(input_values) else None)
                        for k, d in enumerate(skill.inputs)}
        for i, inp_def in enumerate(skill.inputs):
            val = input_values[i] if i < len(input_values) else None
            if not input_visible(inp_def, _raw_by_name):
                # Not shown for the chosen value of its controlling select:
                # never validated, and nothing it holds reaches the skill.
                input_map[inp_def.name] = ""
                continue
            if inp_def.type == "checkbox":
                input_map[inp_def.name] = "true" if val else "false"
                continue
            if inp_def.type in ("file", "output_file"):
                if val is None or (isinstance(val, str) and not val.strip()):
                    if inp_def.required:
                        yield add(f"Warning: please provide: {inp_def.label}"), gr.update(interactive=False, value=None), gr.update()
                        return False
                    # An empty book box means NO book: it is never refilled
                    # from the registry behind the user's back (UI-31).
                    input_map[inp_def.name] = ""
                else:
                    fpath = Path(val.name if hasattr(val, "name") else val)
                    if not fpath.is_file():
                        yield add(f"Warning: file not found at {fpath}"), gr.update(interactive=False, value=None), gr.update()
                        return False
                    input_map[inp_def.name] = str(fpath)
            elif inp_def.type == "files" and inp_def.book_from:
                # Multi-book path textbox: one path per line, opened in place.
                # Nothing is staged or copied — see the render branch for why.
                lines = [ln.strip() for ln in str(val or "").splitlines() if ln.strip()]
                if not lines:
                    if inp_def.required:
                        yield add(f"Warning: please provide: {inp_def.label}"), gr.update(interactive=False, value=None), gr.update()
                        return False
                    input_map[inp_def.name] = ""
                else:
                    missing = [p for p in lines if not Path(p).is_file()]
                    if missing:
                        yield add(
                            "Warning: file not found at "
                            + ", ".join(missing)
                        ), gr.update(interactive=False, value=None), gr.update()
                        return False
                    # De-duplicate: the same book twice would reconcile
                    # someone against themselves.
                    seen: list[str] = []
                    for p in (str(Path(x)) for x in lines):
                        if p not in seen:
                            seen.append(p)
                    input_map[inp_def.name] = "\n".join(seen)
            elif inp_def.type == "files":
                # Multi-file upload: Gradio gives a list of file paths.
                # Stage them into a temp directory so the skill receives
                # a single directory path containing all uploaded files.
                if val is None or (isinstance(val, list) and len(val) == 0):
                    if inp_def.required:
                        yield add(f"Warning: please upload at least one file for: {inp_def.label}"), gr.update(interactive=False, value=None), gr.update()
                        return False
                    input_map[inp_def.name] = ""
                else:
                    file_list = val if isinstance(val, list) else [val]

                    # -- File count cap (security: finding #7) --
                    if len(file_list) > _MAX_FILE_COUNT:
                        yield add(
                            f"Error: too many files — received {len(file_list)}, "
                            f"maximum is {_MAX_FILE_COUNT} per run."
                        ), gr.update(interactive=False, value=None), gr.update()
                        return False

                    stage_dir = make_run_temp(
                        f"pa-skills-{skill.name.lower().replace(' ', '-')}-uploads-")
                    # BNK-14: removed when the run ends, whatever way it ends.
                    state.setdefault("temp_dirs", []).append(stage_dir)
                    staged_names: set[str] = set()
                    for fp in file_list:
                        src = Path(fp.name if hasattr(fp, "name") else fp)
                        if not src.is_file():
                            continue

                        # UI-52: two uploads with one name would overwrite each
                        # other in the staging folder. File names are
                        # case-insensitive on Windows, so compare folded.
                        if src.name.casefold() in staged_names:
                            yield add(
                                f"Error: two uploads are both named **{src.name}** for: "
                                f"{inp_def.label}. Nothing was run. Rename one of them "
                                f"and upload again."
                            ), gr.update(interactive=False, value=None), gr.update()
                            return False

                        # -- Per-file size cap (security: finding #7) --
                        try:
                            file_size = src.stat().st_size
                        except OSError:
                            file_size = 0
                        if file_size > _MAX_UPLOAD_SIZE_BYTES:
                            yield add(
                                f"Error: file **{src.name}** is too large "
                                f"({file_size // (1024 * 1024)} MB) — "
                                f"maximum is {_MAX_UPLOAD_SIZE_BYTES // (1024 * 1024)} MB per file."
                            ), gr.update(interactive=False, value=None), gr.update()
                            return False

                        shutil.copy2(src, stage_dir / src.name)
                        staged_names.add(src.name.casefold())
                    staged_count = len(list(stage_dir.iterdir()))
                    if staged_count == 0:
                        yield add(f"Warning: no valid files found for: {inp_def.label}"), gr.update(interactive=False, value=None), gr.update()
                        return False
                    yield add(f"Staged **{staged_count}** file(s) into temp directory."), gr.update(interactive=False, value=None), gr.update()
                    input_map[inp_def.name] = str(stage_dir)
            elif inp_def.type == "directory":
                if val is None or str(val).strip() == "":
                    if inp_def.required:
                        yield add(f"Warning: please provide: {inp_def.label}"), gr.update(interactive=False, value=None), gr.update()
                        return False
                    input_map[inp_def.name] = ""
                else:
                    _folder = str(val).strip()
                    if not Path(_folder).is_dir():
                        yield add(f"Warning: {inp_def.label} - this folder does not exist: {_folder}. "
                                  "Use Browse... or paste an existing folder path."), gr.update(interactive=False, value=None), gr.update()
                        return False
                    input_map[inp_def.name] = _folder
            elif inp_def.type in ("select", "parser_file"):
                _other_err = _year_pick.check_chosen(val) if inp_def.options_from in _year_pick.FY_SOURCES else None
                if _other_err:
                    yield add(f"Warning: {inp_def.label} - {_other_err}."), gr.update(interactive=False, value=None), gr.update()
                    return False
                # A multiselect dropdown hands back a list. Everything downstream
                # -- run_args substitution, the output filename -- is str.replace()
                # on strings, so join the keys rather than letting a list's repr
                # ("['a', 'b']") become the value.
                if isinstance(val, (list, tuple)):
                    input_map[inp_def.name] = ", ".join(str(v).strip() for v in val if str(v).strip())
                else:
                    input_map[inp_def.name] = str(val or "").strip()
            else:  # text
                input_map[inp_def.name] = str(val or "").strip()
        run.input_map = input_map
        return True

    def _step_dependencies(run):
        add = run.add
        # -- Step 2: check dependencies --
        native_err = _check_native_binaries(skill)
        if native_err:
            yield add(native_err), gr.update(interactive=False, value=None), gr.update()
            return False

        tool_err = _check_external_tools(skill)
        if tool_err:
            yield add(tool_err), gr.update(interactive=False, value=None), gr.update()
            return False
        return True

    def _step_endpoint(run):
        add = run.add
        model_choice = run.model_choice
        # -- Step 3: resolve endpoint config (always; needed later for
        #    materialize_legacy_config), then health-check it only for skills
        #    that actually use an LLM. --
        cfg = _config.load_portable_config()
        endpoints = cfg.get("endpoints") or {}
        active = cfg.get("active_endpoint", "")
        ep = endpoints.get(active) or {}

        if skill.requires.llm:
            yield add("**Checking LLM endpoint…**"), gr.update(interactive=False, value=None), gr.update()

            # UI-49: the endpoint probe plus ONE tiny call with the chosen model,
            # so a wrong model or key fails here, before the long read. The model is
            # never replaced: refused means the run stops.
            health, model_choice = _health.check_with_model(ep, model_choice, active)
            if not health.ok and llm_precheck_mode(skill) == "stop":
                yield add(
                    f"Error: endpoint '{active}' is {health.status}: "
                    f"{_redact_endpoint_secrets(health.detail, ep)}. "
                    "Fix in Data\\settings\\config.yaml and Refresh on the Home tab."
                ), gr.update(interactive=False, value=None), gr.update()
                return False

            if not health.ok:
                # requires.llm_precheck: warn -- the AI step is optional for this
                # skill and it reports its own gap, so the run goes on.
                yield add(llm_precheck_warning(active, health, ep)), \
                    gr.update(interactive=False, value=None), gr.update()
                yield add(
                    "**Running** — continuing WITHOUT a working AI endpoint."
                ), gr.update(interactive=False, value=None), gr.update()
            else:
                _where = _model_notice_text_for(ep, model_choice)
                yield add(
                    f"**Running** — endpoint OK ({ep.get('base_url', '?')}, model: {model_choice}). "
                    "First call may take 30–60s while the model loads."
                    + (f" {_where}" if _where else "")
                ), gr.update(interactive=False, value=None), gr.update()
        else:
            # Deterministic skill — no LLM endpoint required; run fully offline.
            yield add(
                "**Running** — deterministic skill (no LLM required)."
            ), gr.update(interactive=False, value=None), gr.update()
        run.active = active
        run.ep = ep
        run.model_choice = model_choice
        return True

    def _step_output_path(run):
        input_map = run.input_map
        # -- Build output path --
        out_dir = _config.output_dir()
        stamp = datetime.now().strftime("%Y-%m-%d-%H%M%S")

        if skill.output.type == "directory":
            out_path = out_dir / f"{stamp}-{skill.output.suffix}"
            out_path.mkdir(parents=True, exist_ok=True)
        else:
            # Only inputs the skill actually consumes may name the output file,
            # and an entity / assessment-year select never does -- see
            # _output_name_source() for why that is what lets the entity lead
            # every form.
            primary_input = _output_name_source(skill, input_map)
            # A multi-book field holds one path per line; name the output after
            # the first of them rather than splicing a newline into a filename.
            primary_input = (primary_input.splitlines() or [""])[0].strip() or "output"
            # Use .stem for files (strips extension), .name for dirs/paths
            # (takes last component only — avoids embedding full paths in filename).
            p = Path(primary_input)
            stem = p.stem if p.suffix else p.name
            # If the chosen input is itself a prior run output (output_file
            # picker), it already carries a "YYYY-MM-DD-HHMMSS-" stamp; strip it
            # so we don't double-stamp and bloat the path.
            stem = re.sub(r"^\d{4}-\d{2}-\d{2}-\d{6}-", "", stem)
            # A skill with the shared period picker names the range it ran in the
            # file name too (e.g. "...-FY2025-26-Q1-CC-Transactions.xlsx").
            slug = ""
            _names = {i.name for i in skill.inputs}
            if "period" in _names and "custom_start" in _names:
                try:
                    from agents.period_picker import period_slug, resolve_period
                    slug = period_slug(resolve_period(
                        input_map.get("period", ""), input_map.get("custom_start", ""),
                        input_map.get("custom_end", ""))[2])
                except ValueError:
                    slug = ""   # the skill itself reports a bad range
            if slug:
                stem = f"{stem}-{slug}"
            out_path = out_dir / f"{stamp}-{stem}-{skill.output.suffix}{skill.output.extension}"
        run.out_path = out_path

    def _step_config(run):
        active = run.active
        add = run.add
        state = run.state
        # -- Materialise legacy config --
        try:
            legacy_cfg = _config.materialize_legacy_config(active)
            state["legacy_cfg"] = legacy_cfg  # AUD-02: removed by the wrappers below
        except Exception as e:
            yield add(f"Error: config error: {e}"), gr.update(interactive=False, value=None), gr.update()
            return False
        run.legacy_cfg = legacy_cfg
        return True

    def _step_import_run_fn(run):
        add = run.add
        # -- Import the run function --
        try:
            from agents.registry import load_run_function
            run_fn = load_run_function(skill)
        except Exception as e:
            yield add(f"Error: failed to import {skill.entry_point} — {e}"), gr.update(interactive=False, value=None), gr.update()
            return False
        run.run_fn = run_fn
        return True

    def _step_build_kwargs(run):
        ep = run.ep
        input_map = run.input_map
        legacy_cfg = run.legacy_cfg
        model_choice = run.model_choice
        out_path = run.out_path
        state = run.state
        # -- Build kwargs from skill.run_args template --
        work_dir = str(make_run_temp(f"pa-skills-{skill.name.lower().replace(' ', '-')}-"))
        state.setdefault("temp_dirs", []).append(Path(work_dir))   # BNK-14
        kwargs = build_run_kwargs(skill, input_map, out_path, legacy_cfg, model_choice, work_dir)
        # BNK-14: the run starts now (every check above would have refused it
        # with the previous Download button still showing). The previous run's
        # download copies are no longer needed.
        remove_served_copies(served_copies)

        # CC-08: password inputs are never written to the run log.
        secrets = [str(input_map.get(i.name) or "") for i in skill.inputs
                   if getattr(i, "type", "") == "password"]
        # UI-36: the endpoint key never reaches the saved log either.
        secrets += _endpoint_secret_values(ep)
        # UI-36: ONE log file per run, allocated once; every exit path that
        # saves writes to this same path.
        log_path = _runlog.new_log_path(skill.name)
        state["log_path"], state["secrets"], state["out_path"] = log_path, secrets, out_path
        state["started"] = True            # UI-54: past every check; the skill runs next

        def outcome(text):
            # the final error / result text also goes in the "Full log" file
            _runlog.append_outcome(log_path, text, secrets=secrets)
            return text
        run.kwargs = kwargs
        run.log_path = log_path
        run.outcome = outcome
        run.secrets = secrets

    def _step_execute(run):
        add = run.add
        kwargs = run.kwargs
        log = run.log
        log_path = run.log_path
        outcome = run.outcome
        run_fn = run.run_fn
        secrets = run.secrets
        state = run.state
        tick = run.tick
        # -- Execute --
        def work():
            return run_fn(**kwargs)

        # UI-42: direct-mode skills report progress too (the mapper's "AI row n of N"). The panel
        # shows only the newest line under the elapsed time; the saved run log keeps all of them.
        direct_events: list[str] = []
        latest_event = {"line": "", "pacing": ""}

        def on_event(event, elapsed):
            line = _runlog.redact(_runner._format_event(event, elapsed), secrets)
            direct_events.append(line)
            _note_direct_event(latest_event, event, line)

        try:
            if skill.mode == "agent":
                # Agent-mode: use streaming runner for live progress.
                def make_tuple(md: str):
                    return (md, gr.update(interactive=False, value=None), gr.update())

                agent_reply = yield from _runner.run_with_streaming(
                    work, log, make_tuple,
                )
            else:
                # Direct-mode: elapsed-time ticks only.
                def tick_factory(elapsed: int):
                    text = _direct_panel_text(elapsed, latest_event, _runner.is_cancelled())
                    return (
                        tick(text),
                        gr.update(interactive=False, value=None), gr.update(),
                    )

                agent_reply = yield from _runner.run_with_progress(
                    work, tick_factory, on_event=on_event)
        except Exception as e:
            tb = "".join(traceback.format_exception(e))
            state["override"] = ("failed", f"{type(e).__name__}: {e}")
            _runlog.write_run_log(
                log_path, skill_name=skill.name, run_log_lines=log + direct_events, traceback_text=tb,
                secrets=secrets,
            )
            outcome(f"Error: run failed: {e}")
            yield add(
                f"Error: run failed: {e}\n\n"
                f"Full log: `{log_path}`\n\n"
                f"<details><summary>Traceback</summary>\n\n```\n{tb}\n```\n</details>"
            ), gr.update(interactive=False, value=None), gr.update()
            return False

        state["reply"] = agent_reply
        run.agent_reply = agent_reply
        run.direct_events = direct_events
        return True

    def _step_cancellation(run):
        add = run.add
        agent_reply = run.agent_reply
        direct_events = run.direct_events
        log = run.log
        log_path = run.log_path
        outcome = run.outcome
        secrets = run.secrets
        state = run.state
        # -- Handle cancellation --
        if agent_reply == "__CANCELLED__":
            state["override"] = ("cancelled", "The run was stopped by the user.")
            msg = add("**Cancelled** — run was stopped by user.")
            _runlog.write_run_log(log_path, skill_name=skill.name, run_log_lines=log + direct_events,
                                  secrets=secrets)
            outcome("Cancelled: the run was stopped by the user.")
            yield msg, gr.update(interactive=False, value=None), gr.update()
            return False
        return True

    def _step_verify(run):
        add = run.add
        agent_reply = run.agent_reply
        direct_events = run.direct_events
        log = run.log
        log_path = run.log_path
        out_path = run.out_path
        outcome = run.outcome
        secrets = run.secrets
        state = run.state
        # -- Log this run (agent-mode: `log` also carries the tool-call
        #    transcript) regardless of outcome, so a silently-absorbed tool
        #    failure inside a successful-looking agent reply still leaves a
        #    trace on disk. --
        _runlog.write_run_log(log_path, skill_name=skill.name, run_log_lines=log + direct_events,
                              secrets=secrets)

        # -- Verify output --
        yield add("**Verifying output…**"), gr.update(interactive=False, value=None), gr.update()

        if skill.output.type == "directory":
            if not out_path.is_dir() or not any(out_path.iterdir()):
                state["no_output"] = True
                outcome(f"Error: the run did not finish successfully - no output was produced at {out_path}.\n\n{reply_label(skill)}:\n\n{agent_reply}")
                yield add(
                    f"Error: the run did not finish successfully — no output "
                    f"was produced at {out_path}. Check the details below, fix "
                    f"the input, and run again.\n\n"
                    f"Full log: `{log_path}`\n\n"
                    f"**{reply_label(skill)}:**\n\n{agent_reply}"
                ), gr.update(interactive=False, value=None), gr.update()
                return False
            out_abs = str(out_path.resolve())
            state["delivered"] = True       # UI-54: the folder is handed over

            # -- Surface any Review.csv the skill dropped in its output dir --
            # Generic across skills (not KRC-specific): any directory-output
            # skill that writes a "Review.csv" of rows it couldn't fully
            # process gets it rendered inline here instead of only a buried
            # agent-reply line. See ui/_review_csv.py.
            review_section = ""
            review_csv_path = _review_csv.find_review_csv(out_path)
            if review_csv_path is not None:
                try:
                    review_section = _review_csv.render_review_section_html(review_csv_path)
                except Exception:
                    review_section = ""

            extras = _stage_extra_outputs(skill, agent_reply, run_dir=out_path,
                                          heading="Files written by this run",
                                          record=_record_served)
            state["extras"] = extras
            extras_md = f"{extras['block']}\n\n" if extras else ""
            outcome(f"Done. Output folder: {out_abs}\n\n{reply_label(skill)}:\n\n{agent_reply}")
            msg = add(
                f"{_done_heading(agent_reply)}\n\n"
                f"**Output folder:** {out_abs}\n\n"
                f"{extras_md}"
                f"{review_section}"
                f"---\n\n**{reply_label(skill)}:**\n\n{agent_reply}"
            )
            yield msg, gr.update(interactive=False, value=None), gr.update(value=out_abs)
        else:
            # UI-62: the skill says it had nothing to write. Checked before the file, so an
            # empty file left at that path is neither offered nor deleted.
            # A reply that itself reads as failed is not believed: the error below stands.
            # UI-64: the same screen when the run is held back until something is settled.
            held = getattr(agent_reply, "held_back", False)
            if ((held or getattr(agent_reply, "nothing_to_deliver", False))
                    and (_reply_outcome(agent_reply) or ("",))[0] != "failed"):
                state["nothing_to_deliver"] = True
                n = _attention_count(agent_reply)
                heading = (f"{_ATTENTION_HEAD} - {n} item(s) below need a decision" if n
                           else "### Nothing to import yet" if held else "### Nothing to write")
                logged = ("Nothing to import yet: the run finished and no import file was written." if held
                          else "Nothing to write: the run finished and there was nothing to put into a file.")
                outcome(f"{logged}\n\n{reply_label(skill)}:\n\n{agent_reply}")
                # UI-63: a second file the run did write (the card run's workbook) is still offered
                found = "There was nothing to put into a file, so no download is offered."
                extras_md = ""
                if any(e.get("path") for e in getattr(agent_reply, "extra_outputs", ())):
                    extras = _stage_extra_outputs(skill, agent_reply, heading="Files written by this run",
                                                  record=_record_served)
                    if extras:
                        state["extras"] = extras
                        found = "There is nothing to import, so no import file was written."
                        extras_md = f"{extras['block']}\n\n"
                said = "Nothing can be imported yet." if held else f"The run finished. {found}"
                yield add(
                    f"{heading}\n\n"
                    f"{said} The reason is below.\n\n"
                    f"{extras_md}"
                    f"Full log: `{log_path}`\n\n"
                    f"---\n\n**{reply_label(skill)}:**\n\n{agent_reply}"
                ), gr.update(interactive=False, value=None), gr.update()
                return False

            if not out_path.is_file():
                state["no_output"] = True
                outcome(f"Error: the run did not finish successfully - no output file was produced.\n\n{reply_label(skill)}:\n\n{agent_reply}")
                yield add(
                    f"Error: the run did not finish successfully — no output "
                    f"file was produced, so there is nothing to download. "
                    f"Check the details below, fix the input, and run again.\n\n"
                    f"Full log: `{log_path}`\n\n"
                    f"**{reply_label(skill)}:**\n\n{agent_reply}"
                ), gr.update(interactive=False, value=None), gr.update()
                return False

            # TDS-15: a skill can withhold its own download (ReplyWithOutputs
            # withhold_primary) when the run found a blocking problem; the
            # file stays on disk but no button is enabled and no copy staged.
            if getattr(agent_reply, "withhold_primary", False):
                state["override"] = ("not_ready", "A problem must be fixed before the output can be used.")
                outcome(f"Not ready to import: {out_path.name} was written but a problem must be fixed first; no download offered.\n\n{reply_label(skill)}:\n\n{agent_reply}")
                yield add(
                    f"### Not ready to import\n\n"
                    f"The run wrote `{out_path.name}` but found a problem that must be "
                    f"fixed first, so **no download is offered**. Fix it on the "
                    f"review screen (or re-run), then download from there.\n\n"
                    f"---\n\n**{reply_label(skill)}:**\n\n{agent_reply}"
                ), gr.update(interactive=False, value=None), gr.update()
                return False

            # --- Path containment + download staging (security: finding #5) ---
            # 1. Assert the produced file resolves inside output_dir so a buggy
            #    or malicious run_fn can't point us at an arbitrary path.
            # 2. Copy only this file into the per-session download staging dir.
            #    Gradio's file server is allowed ONLY that dir (not all of
            #    outputs/), so other run outputs aren't reachable via the HTTP
            #    route. The durable copy in outputs/ is untouched.
            try:
                resolved = out_path.resolve()
                expected_root = _config.output_dir().resolve()
                if not resolved.is_relative_to(expected_root):
                    outcome(f"Security error: output path {resolved} is outside the expected output directory.")
                    yield add(
                        f"Security error: output path {resolved} is outside "
                        f"the expected output directory ({expected_root}). "
                        "Download aborted."
                    ), gr.update(interactive=False, value=None), gr.update()
                    return False
                staging = _config.download_staging_dir()
                served_path = staging / out_path.name
                shutil.copy2(out_path, served_path)
                _record_served(served_path)
                out_abs = str(served_path.resolve())
            except Exception as e:
                outcome(f"Error: could not stage download file: {e}")
                yield add(
                    f"Error: could not stage download file: {e}"
                ), gr.update(interactive=False, value=None), gr.update()
                return False
            # --- end security block ---
            state["delivered"] = True       # UI-54: staging succeeded, the download is handed over

            extras = _stage_extra_outputs(skill, agent_reply, record=_record_served)
            state["extras"] = extras
            extras_md = f"{extras['block']}\n\n" if extras else ""
            outcome(f"Done. File: {out_path.name}\n\n{reply_label(skill)}:\n\n{agent_reply}")
            msg = add(
                f"{_done_heading(agent_reply)}\n\n"
                f"**File:** {out_path.name}\n\n"
                f"**Saved to:** {out_path.resolve()}\n\n"
                f"Click **{skill.output.download_label}** below.\n\n"
                f"{extras_md}"
                f"---\n\n**{reply_label(skill)}:**\n\n{agent_reply}"
            )
            yield msg, gr.update(value=out_abs, interactive=True), gr.update(value=str(out_path.resolve()))
        return True

    def _run_core(state, *args):
        # Last arg is always model_choice; everything before maps to skill.inputs.
        *input_values, model_choice = args
        log: list[str] = []

        def add(line: str) -> str:
            log.append(line)
            return _colorize_status("\n\n".join(log))

        def tick(line: str) -> str:
            tick_log(log, line)
            return _colorize_status("\n\n".join(log))
        run = _Run(state=state, input_values=input_values, model_choice=model_choice,
                   log=log, add=add, tick=tick)

        if not (yield from _step_validate(run)):
            return
        if not (yield from _step_dependencies(run)):
            return
        if not (yield from _step_endpoint(run)):
            return
        _step_output_path(run)       # no early exit and nothing to yield, so a plain call
        if not (yield from _step_config(run)):
            return
        if not (yield from _step_import_run_fn(run)):
            return
        _step_build_kwargs(run)      # no early exit and nothing to yield, so a plain call
        if not (yield from _step_execute(run)):
            return
        if not (yield from _step_cancellation(run)):
            return
        if not (yield from _step_verify(run)):
            return

    declared = tuple(getattr(skill.output, "extra_outputs", ()) or ())
    if not declared:
        def _run(*args):
            state: dict = {"t0": time.monotonic()}
            last = ""
            try:
                for t in _run_core(state, *args):
                    last = t[0]
                    yield t
                state["completed"] = True
            except Exception as e:
                state.setdefault("override", ("failed", f"{type(e).__name__}: {e}"))
                raise
            finally:
                # AUD-02: success, error, cancel and GeneratorExit all end here.
                _end_run(skill, state, last)
        return _run

    def _run_with_extras(*args):
        state: dict = {"t0": time.monotonic()}
        first = True
        last = ""
        try:
            for t in _run_core(state, *args):
                last = t[0]
                if first:
                    # A new run starts with every extra output disabled and empty.
                    ext = [gr.update(interactive=False, value=None) for _ in declared]
                    ext.append(gr.update(value=""))
                    first = False
                elif state.get("extras") and not state.get("extras_sent"):
                    ext = list(state["extras"]["updates"])
                    ext.append(gr.update(value="\n".join(state["extras"]["paths"])))
                    state["extras_sent"] = True
                else:
                    ext = [gr.update() for _ in range(len(declared) + 1)]
                yield (*t, *ext)
            state["completed"] = True
        except Exception as e:
            state.setdefault("override", ("failed", f"{type(e).__name__}: {e}"))
            raise
        finally:
            _end_run(skill, state, last)
    return _run_with_extras


# ---------------------------------------------------------------------------
# Public: render a tab for a given skill.
# ---------------------------------------------------------------------------

def _open_output_folder(suffix: str, is_dir_output: bool):
    """
    Open the relevant output location in the OS file manager. Directory-output
    skills open their most recent result subfolder; file-output skills open the
    outputs root (where the dated output file is saved).
    """
    base = _config.output_dir()
    target = base
    if is_dir_output and base.is_dir():
        try:
            matches = sorted(
                (q for q in base.glob(f"*-{suffix}") if q.is_dir()),
                key=lambda q: q.stat().st_mtime,
            )
            if matches:
                target = matches[-1]
        except Exception:
            pass
    _config.open_in_file_manager(target)
    return None


def _plain_value(val):
    """A Gradio component value as plain text/paths for the check handler."""
    if val is None:
        return ""
    if isinstance(val, (list, tuple)):
        return [str(getattr(v, "name", v)) for v in val]
    if hasattr(val, "name"):
        return str(val.name)
    return val


def run_check(skill: SkillInfo, values) -> str:
    """The skill's "Check my files" action: its declared check function over
    the form's current values. Touches no output component other than the
    result text, and never raises."""
    from agents.registry import load_check_function  # noqa: PLC0415
    fn = load_check_function(skill)
    if fn is None:
        return "This skill has no check."
    inputs = {inp.name: _plain_value(v) for inp, v in zip(skill.inputs, values)}
    try:
        return str(fn(inputs))
    except Exception as e:  # noqa: BLE001
        return f"ERROR: the files could not be checked ({type(e).__name__}: {e})"


# YE-04: skills drawn by a hand-written screen instead of the generic form. This stays
# the one entry point, so every skill is still drawn through render() exactly once.
_CUSTOM_SCREENS = {"year_end_close": "ui.tabs.year_end"}


def render(skill: SkillInfo, container_tab=None) -> None:
    """
    Render a complete Gradio tab body for the given skill.

    Must be called inside a `with gr.Tab(...)` context. Pass that gr.Tab as
    ``container_tab`` so output-file pickers re-scan and auto-select the newest
    matching file whenever the tab is opened (picks up a prior step's output).
    """
    _screen = _CUSTOM_SCREENS.get(skill.name)
    if _screen:
        import importlib
        importlib.import_module(_screen).render(skill, container_tab=container_tab)
        return
    # Banner: description + native binary status.
    desc = _help._escape_md(skill.description.strip())   # DOC-16: a <placeholder> must show as text
    llm_badge = "🧠 AI-powered" if skill.requires.llm else "⚙️ Deterministic"
    badges = f"`{llm_badge}`"
    if skill.requires.network:
        # Distinct from the LLM badge: its own emoji + a coloured pill (not
        # just another backtick span) so an internet-calling skill is
        # impossible to mistake for a local-only one at a glance.
        badges += (
            ' <span style="background:#e0f2fe;color:#075985;padding:2px 8px;'
            'border-radius:6px;font-size:0.85em;">🌐 Network access</span>'
        )
    banner_parts = [f"## {skill.display_name}  {badges}\n\n{desc}"]
    if skill.requires.native_binaries:
        native_err = _check_native_binaries(skill)
        if native_err is None:
            banner_parts.append("\n\n_Native OCR binaries detected._")
        else:
            banner_parts.append("\n\n_Native binaries missing — see Run button error for details._")

    gr.Markdown("\n".join(banner_parts))

    # Inline help panel (collapsible) — reads the skill's help: block.
    _help.render_inline(skill)

    # Per-input helper text (Tier-1 tooltips) from the help: block.
    _info = _help.input_info_map(skill)

    with gr.Row():
        # Inputs get equal width with the results pane so long output-file
        # picker filenames (e.g. the Part I ledger) fit without truncation.
        with gr.Column(scale=2):
            # Build input components from skill.inputs.
            input_components = []
            input_by_name: dict[str, object] = {}  # inp.name -> its component, for book_from/fy_from wiring below
            output_pickers = []   # (dropdown, refresh_btn, match, file_types)
            scoped_pickers = []   # (dropdown, refresh_btn, input_def, message_md) -- entity_from pickers
            parser_pickers = []   # (dropdown, refresh_btn) for type="parser_file"
            dependent_pickers = []  # (dropdown, input) whose choices follow other inputs (depends_on)
            dynamic_pickers = []  # (dropdown, refresh_btn, options_from_key) for type="select" with options_from
            folder_pickers = []   # (dropdown, refresh_btn, folders_from, auto-picked state) UI-33/44
            browse_buttons = []   # (button, file_comp, input_def, multiple) for native Browse…
            folder_buttons = []   # (button, textbox, input_def) for the native folder Browse…
            # Entity selects that drive a `book_from` prefill must NOT pre-select
            # their first choice. Gradio's .change() does not fire for an initial
            # value, so a pre-selected name would sit above an empty book field —
            # reading as "this book belongs to that person" when nothing was
            # resolved. Start blank; the first real pick fires .change() and fills
            # the book. Selects that are not book_from sources keep their existing
            # pre-select behaviour.
            _book_from_sources = {
                inp.book_from
                for inp in skill.inputs
                if inp.type in ("file", "files") and inp.book_from
            }
            book_status_md: dict[str, object] = {}  # file input name -> its status Markdown
            # UI-25: inputs that declare `group:` are drawn inside that group's
            # collapsed accordion. Values are submitted like any other input;
            # only the layout differs. No group declared = nothing changes.
            _group_titles = {g.name: g.title for g in getattr(skill, "input_groups", ())}
            _group_stack = contextlib.ExitStack()
            _open_group = ""
            check_btn = None
            visible_wiring = []   # (input_def, column) for visible_when
            hint_wiring = []      # (input_def, Markdown) for hint_from
            for inp in skill.inputs:
                _g = getattr(inp, "group", "") or ""
                if _g != _open_group:
                    _group_stack.close()
                    _group_stack = contextlib.ExitStack()
                    _open_group = _g
                    if _g:
                        _group_stack.enter_context(
                            gr.Accordion(_group_titles.get(_g, _g), open=False))
                # BNK-01: visible_when draws the input in a column that shows or
                # hides with the controlling select; hint_from puts the chosen
                # bank's own file-type hint above the upload (a gr.File has no
                # info= slot of its own).
                _vis_stack = contextlib.ExitStack()
                _vis_col = None
                if getattr(inp, "visible_when", ""):
                    _vis_col = _vis_stack.enter_context(gr.Column(visible=input_visible(
                        inp, {i2.name: _select_initial_value(skill, i2.name)
                              for i2 in skill.inputs})))
                    visible_wiring.append((inp, _vis_col))
                if getattr(inp, "hint_from", ""):
                    _hint_md = gr.Markdown(
                        bank_statement_hint(_select_initial_value(skill, inp.hint_from)),
                        elem_classes=["pa-input-hint"])
                    hint_wiring.append((inp, _hint_md))
                if inp.type == "file" and inp.book_from:
                    # A GnuCash book is NOT an upload — it is a live file on
                    # disk that the skill opens read-only, in place. Handing
                    # its path to a gr.File makes Gradio try to move it into
                    # its own cache and serve it to the browser, which fails
                    # outright (InvalidPathError) for any book outside the
                    # working directory — the red "Error" box, on every tab,
                    # for every entity. Widening launch()'s allowed_paths
                    # would "fix" the error by exposing whole book folders
                    # over the local HTTP route (re-opening security finding
                    # MP-05) AND would still copy the book on every pick.
                    # A path textbox needs neither: nothing is served,
                    # nothing is copied, and the resolved path is visible as
                    # text — which is better feedback than a filled-in file
                    # chip anyway. Browse… still sets it; so does typing or
                    # pasting a path.
                    book_status_md[inp.name] = gr.Markdown(
                        "", visible=False, elem_classes=["pa-book-status"],
                    )
                    with gr.Row():
                        comp = gr.Textbox(
                            label=inp.label,
                            placeholder="Pick an entity above, or Browse… to a .gnucash file",
                            lines=1,
                            max_lines=1,
                            scale=5,
                            **_help.maybe_info(gr.Textbox, _info.get(inp.name)),
                            interactive=True,
                        )
                        _brbtn = gr.Button("Browse…", scale=0, min_width=110)
                    browse_buttons.append((_brbtn, comp, inp, False))
                elif inp.type == "file":
                    # A single-file box can only ever hold one file, so the tall
                    # multi-file drop zone is wasted space — pin it to one row.
                    with gr.Row():
                        comp = gr.File(
                            label=inp.label,
                            file_types=list(inp.file_types) if inp.file_types else None,
                            type="filepath",
                            height=_SINGLE_FILE_HEIGHT,
                            scale=5,
                            **_help.maybe_info(gr.File, _info.get(inp.name)),
                            interactive=True,
                        )
                        _brbtn = gr.Button("Browse…", scale=0, min_width=110)
                    browse_buttons.append((_brbtn, comp, inp, False))
                elif inp.type == "output_file":
                    # Pick a prior-step output from the outputs folder, with a
                    # refresh button — same UX as the Review-Mappings CSV picker.
                    if inp.entity_from:
                        _choices, _val, _msg = _scoped_picker_state(
                            inp, _entity_initial_value(skill, inp.entity_from),
                            _select_initial_value(skill, inp.fy_from) if inp.fy_from else None)
                    else:
                        _choices = _scan_output_files(inp.match, tuple(inp.file_types))
                        _val = _choices[0][1] if _choices else None
                        _msg = ""
                    with gr.Row():
                        comp = gr.Dropdown(
                            label=inp.label,
                            choices=_choices,
                            value=_val,
                            allow_custom_value=True,
                            interactive=True,
                            scale=5,
                            **_help.maybe_info(gr.Dropdown, _info.get(inp.name)),
                        )
                        _rbtn = gr.Button("↻", scale=0, min_width=40)
                    if inp.entity_from:
                        _scope_md = gr.Markdown(
                            _msg, visible=bool(_msg), elem_classes=["pa-book-status"])
                        scoped_pickers.append((comp, _rbtn, inp, _scope_md))
                    else:
                        output_pickers.append((comp, _rbtn, inp.match, tuple(inp.file_types)))
                elif inp.type == "files" and inp.book_from:
                    # Several books at once (Inter-entity Matrix) — a path
                    # textbox for exactly the reasons the single-book field is
                    # one, only more so. The gr.File route stages uploads by
                    # copying every picked file into a temp directory, which
                    # for books means duplicating live .gnucash files onto
                    # disk, and refusing outright any book over the upload size
                    # cap. Books are opened read-only in place; none of that
                    # should happen to them. One path per line.
                    book_status_md[inp.name] = gr.Markdown(
                        "", visible=False, elem_classes=["pa-book-status"],
                    )
                    with gr.Row():
                        comp = gr.Textbox(
                            label=inp.label,
                            placeholder=(
                                "Pick entities above, or Browse… to .gnucash "
                                "files — one path per line"
                            ),
                            lines=4,
                            max_lines=10,
                            scale=5,
                            **_help.maybe_info(gr.Textbox, _info.get(inp.name)),
                            interactive=True,
                        )
                        _brbtn = gr.Button("Browse…", scale=0, min_width=110)
                    browse_buttons.append((_brbtn, comp, inp, True))
                elif inp.type == "files":
                    with gr.Row():
                        comp = gr.File(
                            label=inp.label,
                            file_types=list(inp.file_types) if inp.file_types else None,
                            file_count="multiple",
                            type="filepath",
                            scale=5,
                            **_help.maybe_info(gr.File, _info.get(inp.name)),
                            interactive=True,
                        )
                        _brbtn = gr.Button("Browse…", scale=0, min_width=110)
                    browse_buttons.append((_brbtn, comp, inp, True))
                elif inp.type == "parser_file":
                    # Dropdown of the project's known parsers, with a refresh
                    # button. allow_custom_value=True so "Create a new parser"
                    # can still type a brand-new path that isn't on disk yet.
                    _pchoices = _scan_parser_files()
                    with gr.Row():
                        comp = gr.Dropdown(
                            label=inp.label,
                            choices=_pchoices,
                            value=None,
                            allow_custom_value=True,
                            interactive=True,
                            scale=5,
                            **_help.maybe_info(gr.Dropdown, _info.get(inp.name)),
                        )
                        _pbtn = gr.Button("↻", scale=0, min_width=40)
                    parser_pickers.append((comp, _pbtn))
                elif inp.type == "select":
                    if inp.options_from and getattr(inp, "depends_on", ()):
                        # Choices derive from OTHER inputs (e.g. the book and
                        # bank): start empty, refreshed when they change.
                        comp = gr.Dropdown(
                            label=inp.label, choices=[], value=None,
                            allow_custom_value=True, interactive=True,
                            **_help.maybe_info(gr.Dropdown, _info.get(inp.name)),
                        )
                        dependent_pickers.append((comp, inp))
                    elif inp.options_from in _year_pick.FY_SOURCES:
                        # UI-58: the shared year list; "Other (type a year)" reveals a checked box.
                        comp = _year_pick.year_dropdown(
                            inp.label, inp.options_from,
                            **_help.maybe_info(gr.Dropdown, _info.get(inp.name)),
                        )
                    elif inp.options_from:
                        _dchoices = _resolve_options_from(inp.options_from)
                        with gr.Row():
                            comp = gr.Dropdown(
                                label=inp.label,
                                choices=_dchoices,
                                value=(
                                    None
                                    if inp.name in _book_from_sources
                                    else (_dchoices[0][1] if _dchoices else None)
                                ),
                                multiselect=inp.multiselect or None,
                                # A multiselect dropdown with allow_custom_value
                                # turns every stray keystroke into a new "entity"
                                # that resolves to no book — the choices are the
                                # registered entities, and that is the whole list.
                                allow_custom_value=not inp.multiselect,
                                interactive=True,
                                scale=5,
                                **_help.maybe_info(gr.Dropdown, _info.get(inp.name)),
                            )
                            _dbtn = gr.Button("↻", scale=0, min_width=40)
                        dynamic_pickers.append((comp, _dbtn, inp.options_from))
                    else:
                        comp = gr.Dropdown(
                            label=inp.label,
                            choices=list(inp.options),
                            value=inp.options[0] if inp.options else None,
                            allow_custom_value=True,
                            interactive=True,
                            **_help.maybe_info(gr.Dropdown, _info.get(inp.name)),
                        )
                elif inp.type == "directory":
                    # UI-30: same row layout as the file boxes -- textbox plus a
                    # native "Browse..." button. Typing or pasting still works.
                    with gr.Row():
                        if getattr(inp, "folders_from", ""):
                            # UI-33: known folders in a dropdown that still takes
                            # a typed or pasted path; newest run preselected.
                            _fch = _known_folders(inp.folders_from)
                            comp = gr.Dropdown(
                                label=inp.label,
                                choices=_fch,
                                value=(_fch[0][1] if _fch else None),
                                allow_custom_value=True,
                                interactive=True,
                                scale=5,
                                **_help.maybe_info(gr.Dropdown, _info.get(inp.name)),
                            )
                            _frbtn = gr.Button("↻", scale=0, min_width=40)
                            _fauto = gr.State(_fch[0][1] if _fch else "")
                            folder_pickers.append((comp, _frbtn, inp.folders_from, _fauto))
                        else:
                            comp = gr.Textbox(
                                label=inp.label,
                                placeholder="Browse... to a folder, or paste the full folder path",
                                scale=5,
                                **_help.maybe_info(gr.Textbox, _info.get(inp.name)),
                                interactive=True,
                            )
                        _fbtn = gr.Button("Browse…", scale=0, min_width=110)
                    folder_buttons.append((_fbtn, comp, inp))
                elif inp.type == "checkbox":
                    comp = gr.Checkbox(
                        label=inp.label,
                        value=str(getattr(inp, "default", "")).strip().lower() in ("1", "true", "yes", "on"),
                        **_help.maybe_info(gr.Checkbox, _info.get(inp.name)),
                        interactive=True,
                    )
                elif inp.type == "password":
                    comp = gr.Textbox(
                        label=inp.label,
                        type="password",
                        **_help.maybe_info(gr.Textbox, _info.get(inp.name)),
                        interactive=True,
                    )
                else:  # text
                    comp = gr.Textbox(
                        label=inp.label,
                        value=getattr(inp, "default", "") or None,
                        **_help.maybe_info(gr.Textbox, _info.get(inp.name)),
                        interactive=True,
                    )
                input_components.append(comp)
                input_by_name[inp.name] = comp
                # UI-21: a collapsed "What does this file look like?" panel
                # under the picker. Draws nothing for an input without one.
                _help.mount_sample_panel(skill, inp.name)
                _vis_stack.close()
                # UI-25: under the drop zone, the Check button and then ONE
                # panel gathering the samples of the pickers below it.
                if getattr(inp, "gather_samples", ()):
                    if getattr(skill, "check", None) is not None and check_btn is None:
                        check_btn = gr.Button(skill.check.label, variant="secondary")
                    _help.mount_gathered_panel(skill, inp)
            _group_stack.close()

            # BNK-01: show/hide and re-hint inputs when their controlling select changes.
            for _vinp, _vcol in visible_wiring:
                _ctrl = input_by_name[_vinp.visible_when.partition("=")[0].strip()]

                def _toggle(v, _i=_vinp):
                    return gr.update(visible=input_visible(
                        _i, {_i.visible_when.partition("=")[0].strip(): v}))

                _ctrl.change(fn=_toggle, inputs=[_ctrl], outputs=[_vcol])
            for _hinp, _hmd in hint_wiring:
                _hctrl = input_by_name[_hinp.hint_from]
                _hctrl.change(fn=lambda v: gr.update(value=bank_statement_hint(v)),
                              inputs=[_hctrl], outputs=[_hmd])

            # Entity -> GnuCash book prefill wiring (Phase 5 core, 2026-07-30
            # handover): for each `file` input declaring `book_from`, wire the
            # named entity select's `.change()` to auto-fill this file field via
            # _entity_book.book_update(). Done after ALL components are built so
            # book_from/fy_from can reference any input regardless of declaration
            # order in skill.yaml. This is independent of, and does not replace,
            # (UI-31: the ITR Workbook run-time refill was removed; the book
            # reaches the run one way only, visibly, through this box.)
            for inp in skill.inputs:
                if inp.type not in ("file", "files") or not inp.book_from:
                    continue
                _multi = inp.type == "files"
                file_comp = input_by_name[inp.name]
                entity_comp = input_by_name.get(inp.book_from)
                if entity_comp is None:
                    raise ValueError(
                        f"skill.yaml error in '{skill.name}': input '{inp.name}' declares "
                        f"book_from: '{inp.book_from}', but no input named '{inp.book_from}' "
                        f"exists on this skill. Fix the skill.yaml: book_from must name "
                        f"another input's `name` (typically a `select` carrying the entity key)."
                    )
                wiring_inputs = [entity_comp]
                if inp.fy_from:
                    fy_comp = input_by_name.get(inp.fy_from)
                    if fy_comp is None:
                        raise ValueError(
                            f"skill.yaml error in '{skill.name}': input '{inp.name}' declares "
                            f"fy_from: '{inp.fy_from}', but no input named '{inp.fy_from}' "
                            f"exists on this skill. Fix the skill.yaml: fy_from must name "
                            f"another input's `name` (typically a `select` carrying a bare FY "
                            f"string, e.g. '2025-26')."
                        )
                    wiring_inputs.append(fy_comp)

                # A hit writes the path into the field in plain sight and says
                # nothing. A miss leaves the field exactly as it was, which is
                # indistinguishable from "nothing happened" — that one gets a
                # line. See _entity_book.book_status().
                status_md = book_status_md.get(inp.name)

                def _make_book_from_handler(multi=_multi, wiring_inputs=wiring_inputs):
                    # `files` resolves every picked entity into one path per
                    # line and reports which of them had no book; `file`
                    # resolves the one.
                    fill = _entity_book.books_update if multi else _entity_book.book_update
                    say = (
                        _entity_book.books_status_update
                        if multi
                        else _entity_book.book_status_update
                    )
                    # The box's own value goes in too, so a miss can tell a
                    # registered book left over from another entity or FY
                    # (cleared) from a hand-picked path (kept).
                    if len(wiring_inputs) == 2:
                        def _handler(entity_val, fy_val, current):
                            cur = current if isinstance(current, str) else None
                            return (fill(entity_val, fy_val, cur),
                                    say(entity_val, fy_val, cur))
                    else:
                        def _handler(entity_val, current):
                            cur = current if isinstance(current, str) else None
                            return fill(entity_val, None, cur), say(entity_val, None, cur)
                    return _handler

                # Changing the FY must re-resolve too, or the box would keep
                # the book of the previous year (UI-31).
                for _trig in wiring_inputs:
                    _trig.change(
                        fn=_make_book_from_handler(),
                        inputs=[*wiring_inputs, file_comp],
                        outputs=[file_comp, status_md],
                    )

                # ...and the moment the field holds a path — from Browse…,
                # typing, or the prefill above — the "pick a book" line has
                # been answered and goes away.
                file_comp.change(
                    fn=_entity_book.book_status_clear_if_filled,
                    inputs=[file_comp],
                    outputs=[status_md],
                )

            for _scomp, _sbtn, _sinp, _smd in scoped_pickers:
                _ent_comp = input_by_name.get(_sinp.entity_from)
                if _ent_comp is None:
                    raise ValueError(
                        f"skill.yaml error in '{skill.name}': input '{_sinp.name}' declares "
                        f"entity_from: '{_sinp.entity_from}', but no input named "
                        f"'{_sinp.entity_from}' exists on this skill.")

                _scope_inputs = [_ent_comp]
                if _sinp.fy_from:
                    _fy_comp = input_by_name.get(_sinp.fy_from)
                    if _fy_comp is None:
                        raise ValueError(
                            f"skill.yaml error in '{skill.name}': input '{_sinp.name}' declares "
                            f"fy_from: '{_sinp.fy_from}', but no input named "
                            f"'{_sinp.fy_from}' exists on this skill.")
                    _scope_inputs.append(_fy_comp)

                def _rescope(entity_val, fy_val=None, _i=_sinp):
                    ch, val, msg = _scoped_picker_state(_i, entity_val, fy_val)
                    return gr.update(choices=ch, value=val), gr.update(value=msg, visible=bool(msg))

                for _trigger in _scope_inputs:
                    _trigger.change(fn=_rescope, inputs=_scope_inputs, outputs=[_scomp, _smd])
                _sbtn.click(fn=_rescope, inputs=_scope_inputs, outputs=[_scomp, _smd])

            for _dcomp, _dinp in dependent_pickers:
                _srcs = [input_by_name[n] for n in _dinp.depends_on if n in input_by_name]
                if len(_srcs) != len(_dinp.depends_on):
                    raise ValueError(
                        f"skill.yaml error in '{skill.name}': input '{_dinp.name}' "
                        f"depends_on names an input that does not exist.")

                def _refresh_dependent(*vals, _key=_dinp.options_from):
                    return gr.update(choices=_resolve_dependent_options(_key, *vals), value=None)

                for _s in _srcs:
                    _s.change(fn=_refresh_dependent, inputs=_srcs, outputs=[_dcomp])

            # Model dropdown — only meaningful for LLM-powered skills; deterministic
            # skills ignore model_override entirely, so hide it there.
            # Choices are (display_label, raw_name) tuples with capability badges.
            # Construction must not go to the wire; the real list arrives via
            # the deferred load registered just below. See _startup_model_choices
            # for what stands in until then and why it is not a spinner.
            _lazy_sink = _lazy_dropdowns.get()
            if _lazy_sink is None:
                initial_choices, initial_value = _startup_model_choices()
            else:
                # Built after the page loaded, on a request thread. Serve the
                # shared choices cache (the startup prime and the page-wide
                # fill have already answered); only a missing or stale cache
                # probes, and that fills the cache for every later dropdown.
                # Never a placeholder, and never a re-probe per dropdown.
                initial_choices = _refresh_models(use_cache=True)
                initial_value = _default_model_value(initial_choices)
            model_dd = gr.Dropdown(
                label="Model",
                choices=initial_choices,
                value=initial_value,
                allow_custom_value=True,
                interactive=True,
                visible=skill.requires.llm,
            )
            # SEC-32: always present for an AI skill, empty when the model runs
            # here (Gradio 6 does not reliably reveal a part that starts hidden).
            model_notice = None
            if skill.requires.llm:
                model_notice = gr.Markdown(value=_model_notice_text(initial_value))
                model_dd._sec32_notice = model_notice
                model_dd.change(fn=_on_model_notice, inputs=model_dd, outputs=model_notice)
                if _lazy_sink is None:
                    _deferred_model_dropdowns.append(model_dd)
                    _deferred_model_notices.append(model_notice)
                else:
                    _lazy_sink.append(model_dd)
            refresh_models_btn = gr.Button(
                "Refresh model list", variant="secondary", visible=skill.requires.llm,
            )
            with gr.Row():
                run_btn = gr.Button("Run", variant="primary")
                stop_btn = gr.Button("Stop", variant="stop", visible=True)
                reset_btn = gr.Button("Reset", variant="secondary")
            # UI-23: only a skill that declares a check: handler gets this button.
            if check_btn is None and getattr(skill, "check", None) is not None:
                check_btn = gr.Button(skill.check.label, variant="secondary")

        with gr.Column(scale=2):
            # UI-41: line_breaks keeps a result's single newlines as line breaks (they collapsed)
            result_md = gr.Markdown("_Awaiting input._", min_height=200, line_breaks=True)
            # NOTE: created visible=True/interactive=False rather than
            # visible=False. Gradio 6's frontend does not reliably reveal a
            # DownloadButton that starts hidden and is later toggled to
            # visible=True via a streamed/generator update (confirmed: the
            # backend update carries the correct visible=True + value, but
            # the button never mounts). Toggling `interactive` instead keeps
            # the component always mounted, sidestepping that issue.
            # UI-29: a directory-output skill never produces a single file, so
            # this button would stay greyed for ever and duplicate the real
            # "Open output folder" button below. It is created hidden (it is
            # never toggled for these skills, so the Gradio 6 note above does
            # not apply) and stays in the outputs lists so handler arity holds.
            download = gr.DownloadButton(
                label=skill.output.download_label,
                visible=(skill.output.type != "directory"),
                interactive=False,
                variant="primary",
            )
            # WebView2 suppresses the native right-click Copy menu, so the
            # saved path is otherwise uncopyable in the native window.
            # Gradio's built-in copy button (show_copy_button) works there.
            # Created empty and always mounted, same rationale as `download`.
            path_tb = gr.Textbox(
                label="Saved file path",
                value="",
                interactive=False,
                buttons=["copy"],
            )
            # UI-24: extra output files this run wrote (e.g. journal CSVs).
            # Same always-mounted pattern as `download` above: toggled with
            # `interactive`, never `visible`.
            extra_downloads = [
                gr.DownloadButton(
                    label=_x.download_label, visible=True, interactive=False, variant="secondary",
                )
                for _x in getattr(skill.output, "extra_outputs", ())
            ]
            extra_path_tb = (
                gr.Textbox(label="Saved journal path(s)", value="", interactive=False,
                           lines=2, buttons=["copy"])
                if getattr(skill.output, "extra_outputs", ()) else None
            )
            # Every result tab gets a button to open the output location in
            # the file manager (directory skills -> their result folder;
            # file skills -> the outputs folder holding the dated file).
            open_folder_btn = gr.Button(
                "Open output folder",
                variant=("primary" if skill.output.type == "directory" else "secondary"),
            )

    if model_notice is not None:
        refresh_models_btn.click(
            fn=lambda cur: (gr.update(choices=_refresh_models()), _on_model_notice(cur)),
            inputs=model_dd, outputs=[model_dd, model_notice],
        )
    else:
        refresh_models_btn.click(
            fn=lambda: gr.update(choices=_refresh_models()),
            outputs=model_dd,
        )

    # Wire each output-folder picker's refresh button to re-scan the outputs dir.
    for _comp, _rbtn, _match, _fts in output_pickers:
        _rbtn.click(
            fn=lambda m=_match, f=_fts: gr.update(choices=_scan_output_files(m, f)),
            outputs=_comp,
        )

    # UI-33: refresh button of each known-folders dropdown.
    for _comp, _rbtn, _src, _auto in folder_pickers:
        _rbtn.click(fn=lambda cur=None, auto=None, s=_src: _refresh_folder_tracked(s, cur, auto),
                    inputs=[_comp, _auto], outputs=[_comp, _auto])

    # Wire each parser picker's refresh button to re-scan the parser tree.
    for _comp, _pbtn in parser_pickers:
        _pbtn.click(
            fn=lambda: gr.update(choices=_scan_parser_files()),
            outputs=_comp,
        )

    # Wire each options_from dropdown's refresh button to re-resolve its source.
    for _comp, _dbtn, _key in dynamic_pickers:
        _dbtn.click(
            fn=lambda k=_key: gr.update(choices=_resolve_options_from(k)),
            outputs=_comp,
        )

    # Wire each "Browse…" button to the native OS file picker. It opens at the
    # box's remembered folder, validates the picks (extension + size, since the
    # browser filter and upload-staging caps are bypassed), sets the file box,
    # and remembers the folder for next time. Additive: drag-drop still works.
    for _brbtn, _fcomp, _inp, _multiple in browse_buttons:
        _box_key = f"{skill.name}.{_inp.name}"
        _fts = tuple(_inp.file_types) if _inp.file_types else ()
        # The upload size cap exists because uploads get copied into a staging
        # directory. A book is never copied — it is opened read-only where it
        # lies — so capping it only means refusing to open a big book. Real
        # .gnucash files pass 100 MB routinely once a few years of splits are
        # in them.
        _is_book = bool(_inp.book_from)
        # A multi-book field is a path textbox, not a gr.File: the picker's
        # result is text, and it ADDS to what is already there. Books get
        # gathered a few at a time (three from one folder, one from another),
        # and a picker that wiped the previous picks would make that
        # impossible.
        _books_box = _multiple and _is_book

        # `current` leads: Gradio passes `inputs=[...]` positionally, so the
        # textbox's own value has to be the first parameter. With inputs=[]
        # it simply keeps its default.
        def _browse(current=None, bk=_box_key, mult=_multiple, fts=_fts,
                    label=_inp.label, books_box=_books_box, is_book=_is_book):
            valid, warnings = _filedialog.pick_files(
                bk,
                multiple=mult,
                file_types=fts,
                max_size_bytes=None if is_book else _MAX_UPLOAD_SIZE_BYTES,
                title=f"Select file{'s' if mult else ''} — {label}",
            )
            for w in warnings:
                gr.Warning(w)
            if not valid:
                # Cancelled, or every pick was rejected — keep the current value.
                return gr.update()
            if books_box:
                kept = [ln.strip() for ln in (current or "").splitlines() if ln.strip()]
                # Re-picking a book already listed should not list it twice —
                # the matrix would then reconcile someone against themselves.
                for p in valid:
                    if str(p) not in kept:
                        kept.append(str(p))
                return gr.update(value="\n".join(kept))
            return gr.update(value=(valid if mult else valid[0]))

        _brbtn.click(
            fn=_browse,
            inputs=([_fcomp] if _books_box else []),
            outputs=[_fcomp],
        )

    # UI-30: "Browse..." beside every folder box. Opens at the box's remembered
    # folder; a cancelled pick leaves whatever is typed there untouched.
    for _fbtn, _tcomp, _finp in folder_buttons:
        def _browse_folder(current=None, bk=f"{skill.name}.{_finp.name}", label=_finp.label,
                           fsrc=getattr(_finp, "folders_from", "")):
            picked = _filedialog.pick_folder(
                bk, title=f"Select folder - {label}",
                fallback_dir=(_newest_cc_sort_pdfs() if fsrc == "cc_sort_runs" else None))
            return gr.update(value=picked) if picked else gr.update()

        _fbtn.click(fn=_browse_folder, inputs=[_tcomp], outputs=[_tcomp])

    # When this tab is (re)opened, re-scan each output-file picker and
    # auto-select the newest match — picks up a prior step's fresh output.
    if container_tab is not None:
        for _comp, _rbtn, _src, _auto in folder_pickers:
            container_tab.select(fn=lambda cur=None, auto=None, s=_src: _refresh_folder_tracked(s, cur, auto),
                                 inputs=[_comp, _auto], outputs=[_comp, _auto])
        for _comp, _rbtn, _match, _fts in output_pickers:
            def _rescan_newest(m=_match, f=_fts):
                choices = _scan_output_files(m, f)
                return gr.update(
                    choices=choices,
                    value=(choices[0][1] if choices else None),
                )
            container_tab.select(fn=_rescan_newest, inputs=[], outputs=[_comp])
        for _scomp, _sbtn, _sinp, _smd in scoped_pickers:
            def _rescan_scoped(entity_val, fy_val=None, _i=_sinp):
                ch, val, msg = _scoped_picker_state(_i, entity_val, fy_val)
                return gr.update(choices=ch, value=val), gr.update(value=msg, visible=bool(msg))
            _scan_inputs = [input_by_name[_sinp.entity_from]]
            if _sinp.fy_from:
                _scan_inputs.append(input_by_name[_sinp.fy_from])
            container_tab.select(
                fn=_rescan_scoped, inputs=_scan_inputs,
                outputs=[_scomp, _smd])
        for _comp, _dbtn, _key in dynamic_pickers:
            def _rescan_options_from(k=_key):
                return gr.update(choices=_resolve_options_from(k))
            container_tab.select(fn=_rescan_options_from, inputs=[], outputs=[_comp])

    def _handle_stop():
        from .. import _runner
        _runner.request_cancel()
        return "**Cancelled** — stopping after current step."

    stop_btn.click(fn=_handle_stop, outputs=result_md)

    # ── Reset: clear on-screen state + logs, reset input pickers to defaults.
    # Does NOT touch output files on disk — only the current tab's UI state.
    def _reset_output_picker(m, f):
        choices = _scan_output_files(m, f)
        return gr.update(choices=choices, value=(choices[0][1] if choices else None))

    def _reset_options_from_picker(k, blank=False, multi=False):
        # UI-26: a select that drives a book_from prefill opens BLANK (see
        # _book_from_sources above), so Reset puts it back to blank -- an empty
        # list for a multiselect -- never to its first choice, which would
        # refill that entity's book. Any other select keeps the first choice.
        choices = _resolve_options_from(k)
        if blank:
            return gr.update(choices=choices, value=([] if multi else None))
        if k in _year_pick.FY_SOURCES:      # UI-58: the year lists open on their own default
            return gr.update(choices=choices, value=_year_pick.source_default(k))
        return gr.update(choices=choices, value=(choices[0][1] if choices else None))

    # One reset spec per input, in the same order as input_components, so the
    # click handler can return updates that line up with the outputs list.
    reset_specs: list = []  # (component, reset_update_callable)
    for _inp, _comp in zip(skill.inputs, input_components):
        if _inp.type in ("file", "files") and _inp.book_from:
            # These are path Textboxes, not gr.Files -- value=None leaves a
            # textbox showing whatever it already had.
            reset_specs.append((_comp, lambda: gr.update(value="")))
        elif _inp.type in ("file", "files"):
            reset_specs.append((_comp, lambda: gr.update(value=None)))
        elif _inp.type == "output_file" and _inp.entity_from:
            reset_specs.append((
                _comp,
                lambda i=_inp: (lambda s: gr.update(choices=s[0], value=s[1]))(
                    _scoped_picker_state(
                        i, _entity_initial_value(skill, i.entity_from),
                        _select_initial_value(skill, i.fy_from) if i.fy_from else None)),
            ))
        elif _inp.type == "output_file":
            reset_specs.append((
                _comp,
                lambda m=_inp.match, f=tuple(_inp.file_types): _reset_output_picker(m, f),
            ))
        elif _inp.type == "parser_file":
            reset_specs.append((_comp, lambda: gr.update(value=None)))
        elif _inp.type == "select" and _inp.options_from and getattr(_inp, "depends_on", ()):
            # Opens empty and is refilled from the inputs it depends on, so
            # Reset empties it too -- it must not keep vouching for a book or
            # bank that has just been cleared.
            reset_specs.append((_comp, lambda: gr.update(choices=[], value=None)))
        elif _inp.type == "select" and _inp.options_from:
            reset_specs.append((
                _comp,
                lambda k=_inp.options_from, b=(_inp.name in _book_from_sources),
                       m=bool(_inp.multiselect): _reset_options_from_picker(k, b, m),
            ))
        elif _inp.type == "select":
            reset_specs.append((
                _comp,
                lambda o=(_inp.options[0] if _inp.options else None): gr.update(value=o),
            ))
        elif _inp.type in ("directory", "password"):
            reset_specs.append((_comp, lambda: gr.update(value="")))
        elif _inp.type == "checkbox":
            reset_specs.append((_comp, lambda d=(str(getattr(_inp, "default", "")).strip().lower()
                                                 in ("1", "true", "yes", "on")): gr.update(value=d)))
        else:  # text: back to its declared default, as when the form opened
            reset_specs.append((_comp, lambda d=(getattr(_inp, "default", "") or ""): gr.update(value=d)))

    # The entity select resets to blank, so its "book filled from the registry"
    # line must go with it -- otherwise it keeps vouching for a field that has
    # just been cleared.
    for _status_md in book_status_md.values():
        reset_specs.append((_status_md, lambda: gr.update(value="", visible=False)))
    for _scomp, _sbtn, _sinp, _smd in scoped_pickers:
        reset_specs.append((
            _smd,
            lambda i=_sinp: (lambda s: gr.update(value=s[2], visible=bool(s[2])))(
                _scoped_picker_state(
                    i, _entity_initial_value(skill, i.entity_from),
                    _select_initial_value(skill, i.fy_from) if i.fy_from else None)),
        ))

    _extra_components = list(extra_downloads) + ([extra_path_tb] if extra_path_tb is not None else [])

    def _handle_reset():
        from .. import _runner
        _runner.reset_cancel()
        updates = [
            gr.update(value="_Awaiting input._"),   # result_md
            gr.update(interactive=False, value=None),   # download
            gr.update(value=""),   # path_tb
        ]
        updates.extend(gr.update(interactive=False, value=None) for _ in extra_downloads)
        if extra_path_tb is not None:
            updates.append(gr.update(value=""))
        updates.extend(fn() for _c, fn in reset_specs)
        return tuple(updates)

    reset_btn.click(
        fn=_handle_reset,
        outputs=[result_md, download, path_tb] + _extra_components + [_c for _c, _fn in reset_specs],
    )

    if check_btn is not None:
        # Writes ONLY the result text: the download buttons and the saved-path
        # boxes are neither enabled nor cleared by a check.
        check_btn.click(
            fn=lambda *vals, _s=skill: run_check(_s, vals),
            inputs=input_components,
            outputs=[result_md],
        )

    handler = _make_run_handler(skill)
    _run_event = run_btn.click(
        fn=handler,
        inputs=input_components + [model_dd],
        outputs=[result_md, download, path_tb] + _extra_components,
    )
    # BNK-01: a one-run override (reset_after_run) is back to off when the run
    # ends, whether it finished, stopped or failed.
    _reset_after = [_c for _i, _c in zip(skill.inputs, input_components)
                    if getattr(_i, "reset_after_run", False)]
    if _reset_after:
        _run_event.then(fn=lambda: [gr.update(value=False) for _ in _reset_after],
                        inputs=None, outputs=_reset_after)

    open_folder_btn.click(
        fn=lambda _s=skill.output.suffix, _d=(skill.output.type == "directory"):
            _open_output_folder(_s, _d),
        inputs=None, outputs=None,
    )
