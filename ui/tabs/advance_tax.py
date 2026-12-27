"""
ui/tabs/advance_tax.py -- "Advance Tax" tab (ITR > Advance Tax).

Manual-input mode is the PRIMARY path: every field on this tab is a plain,
editable value and the tab is fully usable with NO GnuCash book, NO mapping
and NO entity registry at all -- see advance_tax.py's own module docstring
("MANUAL -- the caller constructs EstimateInput directly... works
standalone"). "Start from book" (below the manual form) is a pure
convenience: it pre-fills the SAME editable fields via advance_tax.from_book,
never a requirement, and its own failure never blocks manual use of the tab.

Follows the established hand-written-tab conventions:
  - ui/tabs/itr_entities.py: the "one key = value per line" / "one item per
    line" textbox editors (simpler and more testable than a Dataframe for a
    handful of rows), the lazy `_paths.ensure_scripts("skill_itr_workbook")` sys.path
    shim, and the named-item CRUD shape (dropdown + Load/Save/Delete,
    archive-not-delete on removal).
  - ui/tabs/itr_mapping_review.py: path anchoring exclusively via
    ui._config.data_root_dir() (never a bare "Data/" prefix -- see
    test_path_anchoring.py), and the entity-choices delegation to
    ._generic._options_from_itr_entities().
  - ui/tabs/_generic.py: the download-staging + open-folder pattern (copy
    the produced file into _config.download_staging_dir() before handing it
    to gr.DownloadButton, since Gradio's allowed_paths would otherwise expose
    the whole outputs/ folder -- security finding #5).

Persistence: named estimates are saved via advance_tax.save_estimate() to
Data/advance_tax/<name>.json, ALWAYS with an explicit
data_root=str(_config_mod.data_root_dir()) (never CWD-relative -- see
advance_tax.py's _estimate_dir() docstring, which calls this UI out by name
as the intended caller of that override). Saved files carry "v": 2; a file
without it was saved by an older version and is never opened or changed.

Advance tax paid is NOT part of a saved estimate: it is one shared list per
entity and year (advance_tax_paid.py, Data/advance_tax/paid/), read by every
estimate. It is changed only by the "Save manual payments" and "Fill from
book" buttons -- never by Load, Save estimate or Compute.
"""
from __future__ import annotations

import datetime
import os
import re
import shutil
from pathlib import Path

import gradio as gr

from agents import _paths, fin_year
from .. import _config as _config_mod
from .. import _help
from . import _year_pick

# ---------------------------------------------------------------------------
# Import the ITR Workbook skill's flat (non-package) scripts/ modules, same
# pattern as itr_entities.py / itr_mapping_review.py.
# ---------------------------------------------------------------------------

def _adv_mod():
    _paths.ensure_scripts("skill_itr_workbook")
    import advance_tax  # noqa: PLC0415
    return advance_tax


def _paid_mod():
    _paths.ensure_scripts("skill_itr_workbook")
    import advance_tax_paid  # noqa: PLC0415
    return advance_tax_paid


_STATUS_CHOICES = ("Individual", "HUF")
_REGIME_CHOICES = ("old", "new")
_GAIN_TYPES = ("STCG_111A", "LTCG_112A", "OTHER")

_HEAD_NAMES = ("salary", "remuneration", "rent", "interest", "tds")
_TYPE_RATE_LABELS = {
    "salary": "Salary TDS", "remuneration": "Partner remuneration TDS (s.194T)",
    "rent": "Rent TDS", "interest": "Interest TDS", "dividend": "Dividend TDS (s.194)",
}
_ONEOFF_HEADS = ("salary", "remuneration", "rent", "interest")   # = oneoff_items.HEADS
_ONEOFF_MULTIPLE = 3.0            # = oneoff_items.ONEOFF_MULTIPLE (shown editable on the screen)
_ONEOFF_LARGE_LIMIT = 100000.0    # = oneoff_items.ONEOFF_LARGE_LIMIT
_HEAD_LABELS = {
    "salary": "Salary",
    "remuneration": "Remuneration + interest on capital (PGBP)",
    "rent": "House property (net)",
    "interest": "Other-sources interest",
    "tds": "TDS credited",
}


# ---------------------------------------------------------------------------
# Estimate persistence paths (anchored via data_root_dir()).
# ---------------------------------------------------------------------------

def _estimates_dir() -> Path:
    return _config_mod.data_root_dir() / "advance_tax"


def _archive_dir() -> Path:
    return _estimates_dir() / "_archive"


# Any free-text name coming from the UI (saved-estimate name, entity name
# used to look up a mapping file) MUST pass through _sanitize_name() before
# it is used in ANY filesystem path construction below -- closes the
# py/path-injection dataflow CodeQL flagged from these values into
# save/load/delete and the book-prefill mapping lookup.
_SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._-]{0,119}$")


def _sanitize_name(raw: str, *, what: str = "name") -> str:
    """Validate + sanitize a user-supplied name before it is used in ANY
    filesystem path join below. os.path.basename() strips any directory
    components first (this is the specific operation static analysis for
    path-injection recognizes as taint-clearing, since it discards
    everything up to and including the last path separator), and the
    regex then further rejects anything but a short run of plain
    characters -- so a value like '../../etc/passwd' is reduced to
    'passwd' by basename() and then still has to match the allowlist."""
    name = os.path.basename((raw or "").strip())
    if not name or not _SAFE_NAME_RE.match(name):
        raise ValueError(
            f"{what} {raw!r} is not valid -- use only letters, digits, spaces, "
            "'.', '_', '-' (no path separators)."
        )
    return name


def _find_by_name(base_dir: Path, filename: str) -> Path | None:
    """Look up an existing file in base_dir by exact filename match via a
    directory LISTING, never by joining the untrusted name onto a path and
    opening it directly. The returned Path always comes from base_dir's own
    iterdir() -- i.e. it is derived purely from the filesystem, never from
    string-concatenation of user-controlled input -- which is what actually
    closes the py/path-injection dataflow (a resolve()+is_relative_to()
    containment check on a joined path, tried first, was NOT enough: static
    analysis still treats the joined Path object as tainted even after a
    containment check, because the check doesn't change what the Path was
    built from). Returns None if base_dir doesn't exist or has no such file
    (both expected -- e.g. before any estimate has ever been saved)."""
    if not base_dir.is_dir():
        return None
    for entry in base_dir.iterdir():
        if entry.is_file() and entry.name == filename:
            return entry
    return None


def _find_in_upload_folder(raw_path: str) -> Path | None:
    """Resolve a Gradio `gr.File` upload's server-side path via a directory
    WALK of Gradio's own managed upload root (gradio.utils.get_upload_folder()
    -- a temp dir Gradio itself controls, distinct from any Data/ location),
    never by using the client-echoed `.name` string directly in a filesystem
    call. Same technique as `_find_by_name()` above and for the same reason:
    a resolve()+is_relative_to() containment check on the joined path was
    tried first for the original 4 alerts and did NOT satisfy CodeQL's
    py/path-injection query -- static analysis still treats a Path built
    from the tainted string as tainted even after a containment check. This
    walks the upload root itself and returns a Path derived purely from
    iterating the filesystem, matched by filename equality against the
    tainted string (comparison only, never concatenation) -- picking the
    most-recently-modified match if more than one file under the upload
    root happens to share a basename, since the handler always runs
    immediately after the matching upload. Returns None if nothing matches
    (upload already cleaned up, or GRADIO_TEMP_DIR not yet created)."""
    if not raw_path:
        return None
    try:
        import gradio.utils as _gr_utils  # noqa: PLC0415

        upload_root = Path(_gr_utils.get_upload_folder())
    except Exception:
        return None
    if not upload_root.is_dir():
        return None
    target_name = os.path.basename(raw_path)
    if not target_name:
        return None
    best: Path | None = None
    best_mtime = -1.0
    for entry in upload_root.rglob("*"):
        if entry.is_file() and entry.name == target_name:
            try:
                mtime = entry.stat().st_mtime
            except OSError:
                continue
            if mtime > best_mtime:
                best, best_mtime = entry, mtime
    return best


# ---------------------------------------------------------------------------
# The entity box (UI-57): one dropdown of the entities in Entities, first on
# the form. The key it holds is the key used everywhere below (the shared paid
# list, the book look-up and the mapping look-up) and it is stored inside the
# estimate. Saved estimates are still named by the Save as box.
# ---------------------------------------------------------------------------

_DEFAULT_STATUS = "Individual"
_NO_ENTITIES_NOTE = (
    "No entities are defined yet. Add one on the **Entities** tab (GnuCash > Entities), "
    "then press the refresh button here."
)


def _entity_choices() -> list[tuple[str, str]]:
    """(label, entity_key) pairs for the entity box -- the shared source every skill form uses."""
    from . import _entity_book  # noqa: PLC0415
    return _entity_book.entity_choices()


def _entity_defaults(entity_key: str) -> tuple[str, str, str]:
    """(status, date of birth, note) for the form, read from the entity's record through the
    app's own loader. A missing status or date of birth leaves that field at its default and
    says so in the note. Never raises: an unreadable record also gives the defaults."""
    key = (entity_key or "").strip()
    if not key:
        return _DEFAULT_STATUS, "", ""
    profile = None
    try:
        _paths.ensure_scripts("skill_itr_workbook")
        import configs  # noqa: PLC0415
        path = _config_mod.data_root_dir() / "itr" / "entities.yaml"
        profile = configs.load_entities(path).get(key)
    except Exception:
        profile = None
    if profile is None:
        return _DEFAULT_STATUS, "", f"The record for **{key}** could not be read, so Status and Date of birth are left at their defaults."
    status = str(profile.status or "").strip()
    dob = str(profile.dob).strip() if profile.dob else ""
    missing = []
    if status not in _STATUS_CHOICES:
        status = _DEFAULT_STATUS
        missing.append("a status")
    if not dob:
        missing.append("a date of birth")
    note = ""
    if missing:
        note = f"The record for **{key}** has no {' or '.join(missing)}, so that field is left at its default."
    return status, dob, note


def _handle_entity_pick(entity_key):
    """The user picked (or cleared) an entity: Status and Date of birth are set from THAT
    entity's record, or to their defaults. Nothing of the previous entity is kept."""
    status, dob, note = _entity_defaults(entity_key)
    return status, dob, gr.update(value=note, visible=bool(note))


def _handle_entity_refresh(current):
    """Reload the entity list (tab select / refresh button). The pick is kept only while it is
    still in the list. With no entities the box says where to add one."""
    choices = _entity_choices()
    keys = {k for _label, k in choices}
    keep = current if current in keys else None
    note = "" if choices else _NO_ENTITIES_NOTE
    return gr.update(choices=choices, value=keep), gr.update(value=note, visible=bool(note))


def _estimate_choices() -> list[tuple[str, str]]:
    adv = _adv_mod()
    names = adv.list_estimates(data_root=str(_config_mod.data_root_dir()))
    return [("(new estimate)", "")] + [(n, n) for n in names]


# ---------------------------------------------------------------------------
# "one item per line" text editors for the list-shaped fields.
# ---------------------------------------------------------------------------

def _parse_paid_lines(text: str) -> tuple[list, list[str]]:
    """Parse "YYYY-MM-DD = amount" lines -> [(date, float), ...]. Returns
    (items, errors); blank lines and '#' comments are ignored."""
    out: list = []
    errors: list[str] = []
    for lineno, raw_line in enumerate((text or "").splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            errors.append(f"line {lineno} ({raw_line!r}): expected 'YYYY-MM-DD = amount'.")
            continue
        d_text, amt_text = line.split("=", 1)
        d_text = d_text.strip()
        amt_text = amt_text.strip()
        try:
            d = datetime.date.fromisoformat(d_text)
        except ValueError:
            errors.append(f"line {lineno} ({raw_line!r}): {d_text!r} is not a YYYY-MM-DD date.")
            continue
        try:
            amt = float(amt_text)
        except ValueError:
            errors.append(f"line {lineno} ({raw_line!r}): {amt_text!r} is not a number.")
            continue
        out.append((d, amt))
    return out, errors


def _format_manual_lines(lines: list) -> str:
    """The manual lines of the shared list, in the editor's 'date = amount' form."""
    return "\n".join(f"{x['date']} = {x['amount']}" for x in lines if x["source"] == "manual")


def _paid_view_md(entity_name: str, fy: str, lines: list) -> str:
    head = f"**Advance tax paid -- {(entity_name or '').strip()} {fy}** (shared by every estimate for this entity and year)"
    if not lines:
        return head + "\n\nNo payments in the list yet."
    paid = _paid_mod()
    rows = ["| Date | Amount | Source |", "|---|---:|---|"]
    for x in lines:
        src = x["source"]
        if paid.is_held(x):
            src += " (held, ticked)" if x.get("confirmed") else " (held, not counted)"
        rows.append(f"| {x['date']} | {x['amount']:,.2f} | {src} |")
    total = sum(x["amount"] for x in lines if paid.is_counted(x))
    held_open = sum(1 for x in lines if paid.is_held(x) and not x.get("confirmed"))
    held_note = (
        f"\n\n**{held_open} payment(s) fall outside an instalment window and are held:** they are not "
        "in the total. They may be last year's self-assessment tax. Tick the ones that are advance "
        "tax in the box below and press **Save ticks**." if held_open else ""
    )
    return (
        head + "\n\n" + "\n".join(rows)
        + f"\n\n**Total paid: {total:,.2f}.** A minus line is a refund or reversal and takes the total down."
        + held_note
    )


def _format_cg_lines(items: list) -> str:
    lines = []
    for i in items or []:
        sale = i.sale_date.isoformat() if i.sale_date else ""
        note = i.note or ""
        lines.append(f"{i.amount}, {i.gain_type}, {sale}, {note}")
    return "\n".join(lines)


def _parse_cg_lines(text: str) -> tuple[list, list[str]]:
    """Parse "amount, gain_type, sale_date, note" lines -> [CapitalGainItem,
    ...]. sale_date and note are optional (leave blank). Blank lines and
    '#' comments are ignored."""
    adv = _adv_mod()
    out: list = []
    errors: list[str] = []
    for lineno, raw_line in enumerate((text or "").splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 2:
            errors.append(
                f"line {lineno} ({raw_line!r}): expected 'amount, gain_type[, sale_date[, note]]'."
            )
            continue
        amt_text, gain_type = parts[0], parts[1]
        sale_text = parts[2] if len(parts) > 2 else ""
        note = parts[3] if len(parts) > 3 else ""
        try:
            amt = float(amt_text)
        except ValueError:
            errors.append(f"line {lineno} ({raw_line!r}): {amt_text!r} is not a number.")
            continue
        if gain_type not in _GAIN_TYPES:
            errors.append(
                f"line {lineno} ({raw_line!r}): gain_type must be one of {', '.join(_GAIN_TYPES)}."
            )
            continue
        sale_date = None
        if sale_text:
            try:
                sale_date = datetime.date.fromisoformat(sale_text)
            except ValueError:
                errors.append(f"line {lineno} ({raw_line!r}): {sale_text!r} is not a YYYY-MM-DD date.")
                continue
        out.append(adv.CapitalGainItem(amount=amt, gain_type=gain_type, sale_date=sale_date, note=note or None))
    return out, errors


# ---------------------------------------------------------------------------
# Form <-> EstimateInput.
# ---------------------------------------------------------------------------

# Field order shared by every function that returns/consumes the full form
# tuple, so render()'s wiring and these helpers can't drift apart silently.
_LY_HEADS = ("salary", "remuneration", "rent", "interest")      # same as advance_tax.LAST_YEAR_HEADS
_TDS_TYPES = ("salary", "remuneration", "rent", "interest", "dividend")   # same as advance_tax.TDS_TYPES
_METHOD_CHOICES = [
    ("Run-rate from this year's actuals", "run_rate"),
    ("Last year's full year", "last_year"),
]
# The ITR-28 fields: they sit at the END of the form so every earlier position is unchanged.
_LY_FIELDS = (
    "method", "growth_pct",                      # growth_pct is the "All heads" helper box only
    *(f"growth_{h}" for h in _LY_HEADS),         # ITR-29: the % each head really uses
    *(f"{h}_ly" for h in _LY_HEADS),
    *(f"rate_{t}" for t in _TDS_TYPES),
    "ly_tcs", "ly_unassigned", "ly_sources",
)

_FORM_FIELDS = (
    "entity_name", "fy", "regime", "status", "dob", "residency", "as_of",
    *(f"{h}_{box}" for h in _HEAD_NAMES for box in ("actual", "one_off", "change")),
    "other_sources_other", "deductions_via", "capital_gains_text",
    *_LY_FIELDS,
)


def _blank_form() -> tuple:
    return (
        "", "", "new", "Individual", "", "", _today().isoformat(),
        *([0.0] * (3 * len(_HEAD_NAMES))),
        0.0, 0.0, "",
        "run_rate", 0.0, *([0.0] * len(_LY_HEADS)), *([0.0] * len(_LY_HEADS)),
        *([0.0] * len(_TDS_TYPES)), 0.0, 0.0, "",
    )


def _sources_to_text(sources: dict) -> str:
    return "\n".join(f"{h}: {sources[h]}" for h in _LY_HEADS if h in sources)


def _sources_from_text(text: str) -> dict:
    out = {}
    for line in (text or "").splitlines():
        head, sep, src = line.partition(":")
        if sep and head.strip() in _LY_HEADS and src.strip():
            out[head.strip()] = src.strip()
    return out


def _input_to_form(input_data) -> tuple:
    head_values: list = []
    for h in _HEAD_NAMES:
        head = getattr(input_data, h)
        head_values.extend([head.actual_to_date, head.one_off, head.change])
    return (
        input_data.entity_name, input_data.fy, input_data.regime, input_data.status,
        input_data.dob or "", input_data.residency or "", input_data.as_of.isoformat(),
        *head_values,
        input_data.other_sources_other, input_data.deductions_via,
        _format_cg_lines(input_data.capital_gains),
        *_ly_to_form(input_data),
    )


def _apply_growth_to_all(value) -> tuple:
    """The All-heads % copied into each head's own % box (one value per head, in _LY_HEADS order)."""
    return tuple([float(value or 0.0)] * len(_LY_HEADS))


def _ly_to_form(input_data) -> tuple:
    """The ITR-28 part of the form, in _LY_FIELDS order."""
    per_head = [input_data.growth_for(h) for h in _LY_HEADS]
    return (
        input_data.method, per_head[0] if len(set(per_head)) == 1 else 0.0, *per_head,
        *(getattr(input_data, h).last_year for h in _LY_HEADS),
        *(input_data.tds_rate_pct.get(t, 0.0) for t in _TDS_TYPES),
        input_data.ly_tds.get("tcs", 0.0), input_data.ly_tds.get("unassigned", 0.0),
        _sources_to_text(input_data.ly_source),
    )


def _form_to_input(*values) -> tuple:
    """Build an EstimateInput from the form's raw component values (positional,
    in _FORM_FIELDS order). Returns (input_data_or_None, errors)."""
    adv = _adv_mod()
    d = dict(zip(_FORM_FIELDS, values))
    errors: list[str] = []

    entity_name = (d["entity_name"] or "").strip()
    fy = (d["fy"] or "").strip()
    if not entity_name:
        errors.append("Entity is required -- pick one from the list.")
    if not fy:
        errors.append("Financial year (YYYY-YY) is required.")
    else:
        other_err = _year_pick.check_chosen(fy)
        if other_err:
            errors.append(f"Financial year - {other_err}.")

    # AUD-24: an empty box counts as today and is then checked like a typed date.
    as_of_text = (d["as_of"] or "").strip()
    try:
        as_of = datetime.date.fromisoformat(as_of_text) if as_of_text else _today()
    except ValueError:
        errors.append(f"'As of' date {d['as_of']!r} is not a valid YYYY-MM-DD date.")
        as_of = None
    if fy and not _year_pick.check_chosen(fy):
        window_error = _as_of_error(fy, as_of)
        if window_error:
            errors.append(window_error)

    cg_items, cg_errors = _parse_cg_lines(d["capital_gains_text"])
    errors.extend(f"Capital gains: {e}" for e in cg_errors)

    method = d["method"] or "run_rate"
    if method not in ("run_rate", "last_year"):
        errors.append(f"Method {method!r} is not one of the two choices.")
    growth_all = float(d["growth_pct"] or 0.0)
    growth = {h: float(d[f"growth_{h}"] or 0.0) for h in _LY_HEADS}
    if not all(-100.0 <= g <= 200.0 for g in (growth_all, *growth.values())):
        errors.append("Growth or decline must be between -100 % and +200 %.")
    rates = {t: float(d[f"rate_{t}"] or 0.0) for t in _TDS_TYPES}
    if any(r < 0 for r in rates.values()):
        errors.append("A TDS rate cannot be negative.")

    if errors:
        return None, errors

    def _head(name: str):
        return adv.ProjectedHead(
            actual_to_date=float(d[f"{name}_actual"] or 0.0),
            one_off=float(d[f"{name}_one_off"] or 0.0),
            change=float(d[f"{name}_change"] or 0.0),
        )

    input_data = adv.EstimateInput(
        entity_name=entity_name, fy=fy, regime=d["regime"], status=d["status"],
        dob=(d["dob"] or "").strip() or None, residency=(d["residency"] or "").strip() or None,
        as_of=as_of,
        salary=_head("salary"), remuneration=_head("remuneration"),
        rent=_head("rent"), interest=_head("interest"), tds=_head("tds"),
        other_sources_other=float(d["other_sources_other"] or 0.0),
        capital_gains=cg_items,
        deductions_via=float(d["deductions_via"] or 0.0),
        method=method, growth_pct_by_head=growth,
        ly_source=_sources_from_text(d["ly_sources"]),
        ly_tds={"tcs": float(d["ly_tcs"] or 0.0), "unassigned": float(d["ly_unassigned"] or 0.0)},
        tds_rate_pct=rates,
    )
    for h in _LY_HEADS:
        getattr(input_data, h).last_year = float(d[f"{h}_ly"] or 0.0)
    return input_data, []


def _as_of_error(fy: str, as_of: datetime.date | None) -> str:
    """AUD-24: "" when ``as_of`` can be used for ``fy``, else one line why not. A date after the last day
    of a year that is over is fine; one before the year, or past a year that still runs, would project
    the year wrongly without saying so. A stopped year is not checked here: Compute says why, and Save
    never asks."""
    if _year_stop(fy):
        return ""
    _paths.ensure_scripts("skill_itr_workbook")
    import parse_gnucash as pg  # noqa: PLC0415
    try:
        start, end = pg.fy_window(fy)
    except ValueError:
        return ""                       # not a year: the rest of the checks say so
    if as_of is None:
        return ""
    if as_of < start:
        return (f"'As of' date {_fmt_date(as_of)} is before FY {fy} starts ({_fmt_date(start)}). "
                "Enter a date inside the year.")
    if as_of > end and _today() <= end:
        return (f"'As of' date {_fmt_date(as_of)} is after FY {fy} ends ({_fmt_date(end)}), and that year "
                "is not over yet. Enter a date inside the year.")
    return ""


# ---------------------------------------------------------------------------
# Handlers.
# ---------------------------------------------------------------------------

def _handle_load(name: str):
    if not name:
        return (*_blank_form(), "Pick a saved estimate, or leave as (new estimate) to start blank.")
    try:
        name = _sanitize_name(name, what="Estimate name")
    except ValueError as e:
        return (*_blank_form(), f"Error: {e}")
    adv = _adv_mod()
    try:
        input_data = adv.load_estimate(name, data_root=str(_config_mod.data_root_dir()))
    except adv.OlderFormatError:
        # Saved by an older version: nothing is filled in, nothing is converted
        # and the file is left exactly as it is.
        return (*[gr.update() for _ in _FORM_FIELDS], adv.OLDER_FORMAT_MESSAGE)
    except Exception as e:
        return (*_blank_form(), f"Error loading {name!r}: {e}")
    form = list(_input_to_form(input_data))
    year_update, year_note = _year_for_load(input_data.fy)
    form[_FORM_FIELDS.index("fy")] = year_update
    msg = f"Loaded estimate **{name}**."
    if year_note:
        msg += " " + year_note
    stored = (form[0] or "").strip()
    if stored not in {key for _label, key in _entity_choices()}:
        # The saved entity is not in the Entities list now. The box refuses a value that is not a
        # choice, so leave it empty, load the rest, and say which entity was stored. The paid list
        # step that follows sees a blank entity and reads nothing.
        form[0] = None
        msg += (f" Its entity {stored!r} is not in the Entities list; "
                "pick one from the list before saving.")
    return (*form, msg)


def _handle_load_for_box(name: str, own_date):
    """AUD-24: _handle_load, plus the date the app itself now has in the "As of" box. A new (blank)
    estimate sets today; a saved estimate's date is its own, so nothing is remembered for it."""
    result = _handle_load(name)
    box = result[_FORM_FIELDS.index("as_of")]
    if str(result[-1]).startswith("Loaded estimate"):
        own_date = None
    elif isinstance(box, str):
        own_date = box
    return (*result, own_date)


def _handle_prefill_for_box(fy, regime, status, entity_name, foreign_report, own_date):
    """AUD-24: _handle_prefill_from_book; a date it wrote into the box stays."""
    result = _handle_prefill_from_book(fy, regime, status, entity_name, foreign_report)
    if isinstance(result[_FORM_FIELDS.index("as_of")], str):
        own_date = None
    return (*result, own_date)


def _handle_as_of_refresh(box: str, own_date):
    """AUD-24: when the tab is opened and the box still holds exactly the date the app put there, both
    move to today. A date the user typed, or one that came with an estimate or a book, stays."""
    if own_date is None or box != own_date:
        return gr.update(), own_date
    today = _today().isoformat()
    return today, today


def _year_for_load(stored):
    """The year box's value for a loaded estimate: (update_or_value, note).

    The box only accepts what is in its list, so a saved year outside the list is added to it
    (just before "Other (type a year)", as a typed year is). A stored year that is not YYYY-YY
    at all (older saves took any text) cannot be added: the box is left on "Other (type a
    year)" and the note says so. Neither case raises."""
    stored = (stored or "").strip()
    choices = _year_pick.source_choices("fy_years")
    if stored in choices:
        return stored, ""
    try:
        year = _year_pick._pp.validate_other_fy(stored)
    except ValueError:
        return _year_pick.OTHER, (
            f"The saved year {stored!r} is not a financial year (YYYY-YY), so the year box is "
            "left on Other (type a year). Pick a year from the list or type one under Other.")
    choices.insert(choices.index(_year_pick.OTHER), year)
    return gr.update(choices=choices, value=year), ""


def _handle_save(name: str, *values):
    try:
        name = _sanitize_name(name, what="Estimate name")
    except ValueError as e:
        return f"Error: {e}"
    input_data, errors = _form_to_input(*values)
    if errors:
        return "Error(s):\n" + "\n".join(f"- {e}" for e in errors)
    adv = _adv_mod()
    try:
        path = adv.save_estimate(name, input_data, data_root=str(_config_mod.data_root_dir()))
    except Exception as e:
        return f"Error saving: {e}"
    return f"Saved to `{path}`."


def _handle_delete(name: str):
    """Archive (never delete) a saved estimate -- same discipline as
    itr_entities.py's mapping/filed-return removal."""
    if not name:
        return "Pick a saved estimate to delete first.", gr.update(choices=_estimate_choices())
    try:
        name = _sanitize_name(name, what="Estimate name")
    except ValueError as e:
        return f"Error: {e}", gr.update(choices=_estimate_choices())
    src = _find_by_name(_estimates_dir(), f"{name}.json")
    if src is None:
        return f"No saved estimate named {name!r}.", gr.update(choices=_estimate_choices())
    archive_dir = _archive_dir()
    archive_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    # dest is built from src.name (filesystem-derived, via the iterdir()
    # lookup above) and a server-generated timestamp -- never from the raw
    # user-supplied name -- so the join here carries no tainted input.
    dest = archive_dir / f"{src.name}.deleted-{stamp}"
    shutil.move(str(src), str(dest))
    return f"Archived to `{dest}` (not permanently deleted).", gr.update(choices=_estimate_choices())


def _terms_for(fy: str):
    """ITR-34: the interest terms of the year's rules file (the user's own folder first). A year
    with no rules file has the built-in ones; an impossible value raises rules.RulesError."""
    _paths.ensure_scripts("skill_itr_workbook")
    import interest_234  # noqa: PLC0415
    import rules as rules_engine  # noqa: PLC0415
    try:
        rules = rules_engine.load_rules(
            [_config_mod.data_root_dir() / "itr" / "rules", rules_engine.canonical_rules_dir()], fy)
    except rules_engine.RulesError:
        return interest_234.BUILTIN_TERMS
    return interest_234.terms_from_rules(rules)


def _paid_intro_md(terms=None) -> str:
    """The text above the paid list. With no terms (before the tab is opened) it names no date."""
    if terms is None:
        outside = "the instalment windows"
    else:
        mid, last = terms.payment_window_parts()
        outside = f"{mid} or {last}"
    return (
        "### Advance tax paid (shared list for this entity and year)\n"
        "Every estimate for this entity and year reads this one list. It changes only when you press "
        "**Save manual payments**, **Save ticks** or **Fill from book** -- never on Load, Save estimate or Compute. "
        "Book advance tax to the account tagged advance tax and self-assessment tax to the account tagged "
        f"self-assessment. Advance-tax payments dated outside {outside} are held until "
        "you tick them in the Held box."
    )


def _held_info(terms=None) -> str:
    if terms is None:
        outside = "the instalment windows"
    else:
        mid, last = terms.payment_window_parts()
        outside = f"{mid} and {last}"
    return (
        f"Payments booked to the advance-tax account on a date outside {outside} "
        "are not counted until ticked here (they may be last year's self-assessment tax). Tick the ones "
        "that are advance tax, then Save ticks."
    )


def _handle_year_texts(fy: str):
    """ITR-34: the dates named on the screen follow the picked year's rules file."""
    try:
        terms = _terms_for((fy or "").strip())
    except Exception as e:  # an impossible value: say which, and name no date
        return f"**{e}**", gr.update(info=_held_info())
    return _paid_intro_md(terms), gr.update(info=_held_info(terms))


_OLD_MARKS_NOTE = (
    "**The instalment dates in the tax rules file changed after the last Fill from book. The held marks "
    "in the paid list are from before: press Fill from book.**"
)


def _old_marks_note(entity_name: str, fy: str, lines: list) -> str:
    """ITR-34: the line saying the held marks are out of date, or "". A rules file that cannot be
    used says so elsewhere (year texts, Compute, Fill from book)."""
    try:
        terms = _terms_for(fy)
        old = _paid_mod().marks_are_old(entity_name, fy, lines, terms,
                                        data_root=str(_config_mod.data_root_dir()))
    except Exception:  # noqa: BLE001 - showing the list never fails on this
        return ""
    return _OLD_MARKS_NOTE if old else ""


def _next_instalment_md(estimate) -> str:
    """The next instalment for both regimes, or a plain line when none is left."""
    parts = []
    for label, reg in (("New regime", estimate.new_regime), ("Old regime", estimate.old_regime)):
        nxt = reg.next_due_instalment
        if nxt["none_left"]:
            parts.append(f"- {label}: no instalment left -- the last one fell due on {estimate.terms.long(3)}.")
        else:
            parts.append(
                f"- {label}: **{nxt['label']}**, due {nxt['due_date'].strftime('%d %b %Y')}; "
                f"due so far {nxt['due_so_far']:,.2f}, paid so far {nxt['paid_so_far']:,.2f}, "
                f"**to pay {nxt['to_pay']:,.2f}**"
            )
    return "**Next instalment**\n" + "\n".join(parts)


def _paid_so_far_md(input_data, paid_lines: list) -> str:
    """The paid-so-far line of the result: names the entity and year whose list was
    read, and says in words when nothing is recorded (never a bare 0.00)."""
    who = f"{input_data.entity_name.strip()} FY {input_data.fy}"
    if not paid_lines:
        return (
            f"**Advance tax paid so far:** none recorded for {who}. "
            "Check the entity name and year with Show paid list, or use Fill from book."
        )
    total = sum(x["amount"] for x in paid_lines)
    n = len(paid_lines)
    return (
        f"**Advance tax paid so far, from the shared list for {who}:** "
        f"{total:,.2f} ({n} line{'s' if n != 1 else ''})"
    )


def _unsaved_box_warning(box_text, loaded, key: str, paid_lines: list) -> list[str]:
    """One warning line when the paid box differs from what is saved for this
    pair (or was filled for another pair). Read-only; [] when nothing to say."""
    if box_text is None:
        return []
    warning = ["The paid box has changes that are not saved; this estimate used the saved list."]
    same_pair = isinstance(loaded, dict) and loaded.get("key") == key
    if not same_pair:
        return warning if (box_text or "").strip() else []
    saved = sorted((x["date"], round(x["amount"], 2)) for x in paid_lines if x["source"] == "manual")
    items, errors = _parse_paid_lines(box_text)
    boxed = sorted((d.isoformat(), round(a, 2)) for d, a in items)
    if errors or boxed != saved:
        return warning
    return []


def _handle_compute(*values):
    """Compute both regimes and write the .xlsx workbook. Returns
    (status_markdown, download_update, open_folder_path).

    The third element feeds `out_path_state`, a `gr.State` (not a
    `gr.Textbox`) -- State values are session-scoped server-side and are
    never part of the client-facing event payload, so this function must
    return the raw path string here, never `gr.update(...)` (State's
    postprocess() passes its value through untouched, it does not unwrap a
    Gradio update dict). See out_path_state's declaration in render() for
    why State (not a hidden Textbox) is what actually closes the
    py/path-injection dataflow into `_open_output_folder()`."""
    # The two extra inputs (the paid box text and the loaded-pair state) are only
    # read, to say whether the box has unsaved changes; Compute never saves or
    # changes the box.
    box_text, loaded = None, None
    if len(values) == len(_FORM_FIELDS) + 2:
        box_text, loaded = values[-2], values[-1]
        values = values[:-2]
    input_data, errors = _form_to_input(*values)
    if errors:
        return "Error(s):\n" + "\n".join(f"- {e}" for e in errors), gr.update(interactive=False, value=None), ""
    stop = _year_stop(input_data.fy)
    if stop:
        return stop, gr.update(interactive=False, value=None), ""

    adv = _adv_mod()
    _paths.ensure_scripts("skill_itr_workbook")
    import rules as rules_engine  # noqa: PLC0415
    import write_advance_tax_workbook as writer  # noqa: PLC0415

    # Advance tax paid comes from the shared list for this entity and year. A
    # list that cannot be read stops the run: treating it as "nothing paid"
    # would silently overstate the s.234C interest.
    try:
        paid_lines = _paid_mod().load_paid(
            input_data.entity_name, input_data.fy, data_root=str(_config_mod.data_root_dir()),
        )
        # ITR-33: a held payment (outside an instalment window) counts only once it is ticked.
        all_lines = paid_lines
        paid_lines = [x for x in all_lines if _paid_mod().is_counted(x)]
        input_data.advance_tax_paid = [(datetime.date.fromisoformat(x["date"]), x["amount"]) for x in paid_lines]
        held_open = sum(1 for x in all_lines if not _paid_mod().is_counted(x))
        pair_key = _paid_mod().paid_key(input_data.entity_name, input_data.fy)
    except ValueError as e:
        return f"Error: {e}", gr.update(interactive=False, value=None), ""

    overlay_dir = _config_mod.data_root_dir() / "itr" / "rules"
    try:
        rules = rules_engine.load_rules([overlay_dir, rules_engine.canonical_rules_dir()], input_data.fy)
    except rules_engine.RulesError as e:
        return f"Error: no tax rules found for FY {input_data.fy}: {e}", gr.update(interactive=False, value=None), ""

    try:
        estimate = adv.build_estimate(input_data, rules)
    except rules_engine.RulesError as e:
        return f"Error: {e}", gr.update(interactive=False, value=None), ""
    except Exception as e:
        return f"Error computing estimate: {e}", gr.update(interactive=False, value=None), ""

    # Persisted to Data/advance_tax/ (created at runtime if absent) -- NOT
    # the generic Data/outputs/ folder, so the output workbook lives
    # alongside the saved-estimate JSON for this feature, per the brief.
    out_dir = _estimates_dir()
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y-%m-%d-%H%M%S")
    safe_name = "".join(c if c.isalnum() or c in "-_" else "_" for c in input_data.entity_name) or "estimate"
    out_path = out_dir / f"{stamp}-{safe_name}-advance-tax.xlsx"
    try:
        writer.write_workbook(estimate, out_path)
    except Exception as e:
        return f"Error writing workbook: {e}", gr.update(interactive=False, value=None), ""

    # Download-staging (security: same pattern as _generic._make_run_handler
    # -- Gradio's allowed_paths would otherwise expose the whole outputs/
    # folder, so only this one file is copied into the narrower staging dir).
    staging = _config_mod.download_staging_dir()
    staging.mkdir(parents=True, exist_ok=True)
    served_path = staging / out_path.name
    shutil.copy2(out_path, served_path)

    lines = [
        "### Done\n",
        f"**New regime tax liability:** {estimate.new_regime.tax_liability:,.2f}",
        f"**Old regime tax liability:** {estimate.old_regime.tax_liability:,.2f}",
        *([estimate.terms.note()] if estimate.terms.note() else []),
        *filter(None, [_old_marks_note(input_data.entity_name, input_data.fy, all_lines)]),
        *([f"**Method:** last year's full year, scaled by {input_data.growth_summary()}. The TDS to date is "
           "not used; the full-year TDS below replaces it."] if input_data.method == "last_year" else []),
        f"**Full-year TDS taken off:** {estimate.tds_full_year:,.2f}",
        _paid_so_far_md(input_data, paid_lines),
        *([f"{held_open} advance-tax payment(s) outside an instalment window are held and not counted; "
           "tick them in the Held box if they are advance tax."] if held_open else []),
        *_unsaved_box_warning(box_text, loaded, pair_key, paid_lines),
        *estimate.credit_warnings,
        _next_instalment_md(estimate),
        f"**Saved to:** {out_path.resolve()}",
    ]
    if estimate.undated_capital_gains:
        lines.append(
            f"\n**Flag -- {len(estimate.undated_capital_gains)} undated capital-gains item(s)** "
            f"totalling {estimate.undated_cg_amount:,.2f} -- no s.234C first-proviso relief given."
        )
    return (
        "\n\n".join(lines),
        gr.update(value=str(served_path.resolve()), interactive=True),
        str(out_path.resolve()),
    )


def _find_output_workbook(raw_path: str) -> Path | None:
    """Resolve a just-written .xlsx workbook's path via a directory WALK of
    `_estimates_dir()` (Data/advance_tax), matched by filename equality,
    never by wrapping the raw string directly in a `Path(...)` call. Same
    technique as `_find_by_name()`/`_find_in_upload_folder()` above, applied
    here because CodeQL's py/path-injection query treats ANY parameter of a
    function wired as a Gradio event handler as a remote-flow source --
    regardless of whether the wired component is a `gr.State` or a
    `gr.Textbox` -- so converting `out_path_state` to `gr.State` alone did
    not close this dataflow into `_config_mod.open_in_file_manager()`. This
    walks `_estimates_dir()` itself and returns a Path derived purely from
    iterating the filesystem (comparison only, never concatenation),
    picking the most-recently-written match on a name collision. Returns
    None if nothing matches (dir absent, or the file was moved/deleted
    since compute)."""
    if not raw_path:
        return None
    base_dir = _estimates_dir()
    if not base_dir.is_dir():
        return None
    target_name = os.path.basename(raw_path)
    if not target_name:
        return None
    best: Path | None = None
    best_mtime = -1.0
    for entry in base_dir.rglob("*"):
        if entry.is_file() and entry.name == target_name:
            try:
                mtime = entry.stat().st_mtime
            except OSError:
                continue
            if mtime > best_mtime:
                best, best_mtime = entry, mtime
    return best


def _open_output_folder(target_path: str):
    resolved = _find_output_workbook(target_path)
    if resolved is not None:
        _config_mod.open_in_file_manager(resolved)
    return None


# ---------------------------------------------------------------------------
# The shared advance-tax-paid list (one per entity and year).
# ---------------------------------------------------------------------------

def _pair_state(entity_name: str, fy: str) -> dict:
    """What the paid box was last filled for: the key the list is stored under,
    plus the entity and year as typed (for messages). Raises ValueError for a
    name or year that cannot be a key."""
    fy = (fy or "").strip()
    return {"key": _paid_mod().paid_key(entity_name, fy), "entity": (entity_name or "").strip(), "fy": fy}


# The view, the box and the state, all cleared: nothing of an earlier pair stays on screen.
_PAID_CLEARED = ("", "", None)
_PAID_UNCHANGED = (gr.update(), gr.update(), gr.update())


def _paid_outputs(entity_name: str, fy: str, lines: list, note: str = ""):
    md = _paid_view_md(entity_name, fy, lines)
    old_marks = _old_marks_note(entity_name, fy, lines)
    if old_marks:
        md = old_marks + "\n\n" + md
    return (
        md + ("\n\n" + note if note else ""),
        _format_manual_lines(lines),
        _pair_state(entity_name, fy),
    )


def _handle_show_paid(entity_name: str, fy: str):
    """Show the shared list for this entity and year. Read-only. Returns
    (view, manual-lines box, loaded-pair state)."""
    fy = (fy or "").strip()
    try:
        lines = _paid_mod().load_paid(entity_name, fy, data_root=str(_config_mod.data_root_dir()))
    except ValueError as e:
        return (f"Error: {e}", "", None)
    return _paid_outputs(entity_name, fy, lines)


def _handle_show_paid_if_loaded(entity_name: str, fy: str):
    """After a Load, show the shared list for the loaded entity and year; when
    nothing was loaded (blank entity or year) leave the view as it is."""
    if not (entity_name or "").strip() or not (fy or "").strip():
        return _PAID_UNCHANGED
    return _handle_show_paid(entity_name, fy)


def _handle_refresh_paid(entity_name: str, fy: str, loaded):
    """Fired when the Entity is picked or the Financial year box is left or submitted:
    reload the view and the box for the pair now typed, so the box never holds
    another pair's lines. A blank or invalid name or year clears all three. When
    the box already holds this pair it is left alone (unsaved edits survive)."""
    entity_name = (entity_name or "").strip()
    fy = (fy or "").strip()
    if not entity_name or not fy:
        return _PAID_CLEARED
    try:
        key = _paid_mod().paid_key(entity_name, fy)
    except ValueError:
        return _PAID_CLEARED
    if isinstance(loaded, dict) and loaded.get("key") == key:
        return _PAID_UNCHANGED
    return _handle_show_paid(entity_name, fy)


def _handle_save_manual(entity_name: str, fy: str, manual_text: str, loaded=None):
    """Replace the manual lines of the shared list with the editor's text; the
    lines filled from the book are left exactly as they are.

    Guard: the box is saved only into the list it was filled for. `loaded` is
    the state set by every handler that fills the box; when the typed pair's key
    differs from it (or nothing was loaded), nothing is written anywhere."""
    fy = (fy or "").strip()
    paid = _paid_mod()
    try:
        key = paid.paid_key(entity_name, fy)
    except ValueError as e:
        return f"Error: {e}", gr.update(), gr.update()
    if not isinstance(loaded, dict) or loaded.get("key") != key:
        typed = f"{(entity_name or '').strip()} FY {fy}"
        if isinstance(loaded, dict):
            msg = (
                f"Nothing was saved. The box holds the list for {loaded.get('entity')} FY {loaded.get('fy')}. "
                f"Show the paid list for {typed} first, then edit and save."
            )
        else:
            msg = f"Nothing was saved. The box has not been loaded yet. Show the paid list for {typed} first, then edit and save."
        return msg, gr.update(), gr.update()
    items, errors = _parse_paid_lines(manual_text)
    if errors:
        return "Error(s):\n" + "\n".join(f"- {e}" for e in errors), gr.update(), gr.update()
    root = str(_config_mod.data_root_dir())
    try:
        paid.save_manual(entity_name, fy, items, data_root=root)
        lines = paid.load_paid(entity_name, fy, data_root=root)
    except ValueError as e:
        return f"Error: {e}", gr.update(), gr.update()
    return _paid_outputs(entity_name, fy, lines, "Manual payments saved.")


def _handle_held_boxes(entity_name: str, fy: str, loaded=None):
    """ITR-33: the check boxes for the held payments of the list the paid box was loaded for (read
    only). Hidden when the pair is not loaded or nothing is held."""
    hidden = gr.update(choices=[], value=[], visible=False)
    fy = (fy or "").strip()
    paid = _paid_mod()
    try:
        key = paid.paid_key(entity_name, fy)
    except ValueError:
        return hidden
    if not isinstance(loaded, dict) or loaded.get("key") != key:
        return hidden
    try:
        lines = paid.load_paid(entity_name, fy, data_root=str(_config_mod.data_root_dir()))
    except ValueError:
        return hidden
    choices, ticked = paid.held_choices(lines)
    return gr.update(choices=choices, value=ticked, visible=bool(choices))


def _handle_save_ticks(entity_name: str, fy: str, ticked, loaded=None):
    """ITR-33: save which held payments are advance tax. Only the held lines' ticks change; the manual
    lines, the box and every other line stay as they are. Same guard as Save manual payments: it writes
    only into the list the box was loaded for."""
    fy = (fy or "").strip()
    paid = _paid_mod()
    try:
        key = paid.paid_key(entity_name, fy)
    except ValueError as e:
        return f"Error: {e}", gr.update(), gr.update()
    if not isinstance(loaded, dict) or loaded.get("key") != key:
        return (
            f"Nothing was saved. Show the paid list for {(entity_name or '').strip()} FY {fy} first, "
            "then tick and save.", gr.update(), gr.update(),
        )
    root = str(_config_mod.data_root_dir())
    try:
        n, ignored = paid.save_confirmations(entity_name, fy, list(ticked or []), data_root=root)
        lines = paid.load_paid(entity_name, fy, data_root=root)
    except ValueError as e:
        return f"Error: {e}", gr.update(), gr.update()
    note = f"Ticks saved: {n} held payment(s) now count as advance tax."
    if ignored:
        note += f" {len(ignored)} ticked box(es) no longer match a held payment and were ignored."
    md = _paid_outputs(entity_name, fy, lines, note)[0]
    return md, gr.update(), gr.update()


def _oneoff_mod():
    _paths.ensure_scripts("skill_itr_workbook")
    import oneoff_items  # noqa: PLC0415
    return oneoff_items


_ONEOFF_HIDDEN = gr.update(choices=[], value=[], visible=False)


def _handle_find_oneoff(entity_name: str, fy: str, multiple, limit):
    """ITR-32: read the entity's registered book (the same read as Prefill from book: up to today, never
    past 31 March) and list postings that look like one-offs, as suggestions. Ticks saved earlier for this
    entity and year are put back on the items that still match; nothing else is ticked. Read only: nothing is
    written and no box changes. Returns (check boxes, message, the pair the boxes were filled for)."""
    fy = (fy or "").strip()
    oo = _oneoff_mod()
    try:
        key = _paid_mod().paid_key(entity_name, fy)
        entity_key = _sanitize_name(entity_name, what="Entity name")
        multiple, limit = oo.check_settings(multiple, limit)
    except ValueError as e:
        return _ONEOFF_HIDDEN, f"Error: {e}", None
    try:
        import parse_gnucash as pg  # noqa: PLC0415

        from . import _entity_book  # noqa: PLC0415

        as_of, why = _book_as_of(fy)
        if as_of is None:
            return _ONEOFF_HIDDEN, why.replace("Nothing was filled.", "Nothing was searched."), None
        book_path = _entity_book.resolve_for_ui(entity_key, fy)
        if not book_path:
            return (_ONEOFF_HIDDEN,
                    f"No book registered for {(entity_name or '').strip()} FY {fy}, so nothing was searched. "
                    "Register one on the Entities tab.", None)
        book = pg.parse_book(book_path)
        _tree, result = _tree_and_mapping(entity_key, book, as_of, keep_zero=True)
        items = oo.find_oneoff(result.resolved, book, fy, as_of, multiple, limit)
    except Exception as e:
        return _ONEOFF_HIDDEN, f"Error searching the book: {e}", None
    note_tail = ""
    try:
        saved = oo.load_ticks(entity_name, fy, data_root=str(_config_mod.data_root_dir()))
    except ValueError as e:
        saved = []
        note_tail = f" {e} Nothing is ticked."
    rows, ticked, kept = oo.choices(items, saved, _HEAD_LABELS)
    msg = (f"Book read up to {_fmt_date(as_of)}: {len(items)} possible one-off item(s) found "
           f"(a posting of {multiple:g} times the head's usual one, or {limit:,.0f} or more on an account "
           "that does not post most months). They are suggestions only: tick the ones that will not repeat, "
           "then press Use ticked as one-off.")
    if kept:
        msg += f" {kept} earlier tick(s) kept."
    if not items:
        msg = f"Book read up to {_fmt_date(as_of)}: no one-off item found."
    return gr.update(choices=rows, value=ticked, visible=bool(rows)), msg + note_tail, {
        "key": key, "entity": (entity_name or "").strip(), "fy": fy}


def _handle_use_oneoff(entity_name: str, fy: str, ticked, found):
    """ITR-32: save the ticks and put each head's ticked total into that head's one-off box. The box is
    REPLACED by the sum, never added to, so pressing twice gives the same figure. A head with nothing
    ticked keeps its box as it is. Same guard as Save manual payments: it works only for the entity and
    year the boxes were filled for. Returns (salary, remuneration, rent, interest one-off boxes, message)."""
    keep = tuple(gr.update() for _ in _oneoff_mod().HEADS)
    fy = (fy or "").strip()
    oo = _oneoff_mod()
    try:
        key = _paid_mod().paid_key(entity_name, fy)
    except ValueError as e:
        return (*keep, f"Error: {e}")
    if not isinstance(found, dict) or found.get("key") != key:
        return (*keep, f"Nothing was changed. Find the one-off items for {(entity_name or '').strip()} FY {fy} "
                       "first, then tick and press the button.")
    records, bad = [], 0
    for tok in ticked or []:
        rec = oo.parse_token(tok)
        if rec is None:
            bad += 1
        else:
            records.append(rec)
    try:
        oo.save_ticks(entity_name, fy, records, data_root=str(_config_mod.data_root_dir()))
    except (ValueError, OSError) as e:
        return (*keep, f"Error saving the ticks: {e}")
    sums = oo.sums_by_head(records)
    boxes = tuple(gr.update(value=sums[h]) if h in sums else gr.update() for h in oo.HEADS)
    if not records:
        return (*boxes, "Ticks saved: nothing is ticked, so no one-off box was changed.")
    parts = ", ".join(f"{_HEAD_LABELS[h]} {sums[h]:,.2f}" for h in oo.HEADS if h in sums)
    msg = f"Ticks saved. One-off set to: {parts}. Compute to see the estimate with them."
    if bad:
        msg += f" {bad} ticked box(es) could not be read and were ignored."
    return (*boxes, msg)


def _today() -> datetime.date:
    """Today's date. One place, so a test can pin the clock."""
    return datetime.date.today()


def _fmt_date(d: datetime.date) -> str:
    return f"{d.day} {d:%b %Y}"


def _year_stop(*years: str) -> str:
    """"" when every year can be worked on. Else why not, in one line: a tax rules file the year rule
    cannot read, or a year that does not run from 1 April to 31 March (its instalment dates and
    interest rules are not known). Showing, loading, saving and deleting saved entries never ask."""
    try:
        fin_year.check()
        for fy in years:
            text = fin_year.stop_text(int((fy or "")[:4]))
            if text:
                return text + " Nothing was written."
    except fin_year.YearRuleError as e:
        return f"{e} Nothing was written."
    except ValueError:
        return ""                       # not a year: the caller's own year check says so
    return ""


def _book_as_of(fy: str) -> tuple[datetime.date | None, str]:
    """ITR-30: the date the current year's book is read up to: today, but never past the last day of the
    year. (None, a plain one-line reason) when that date falls before the first day of the year, i.e. a
    year that has not started, or when the year is not one this screen can work on."""
    stop = _year_stop(fy)
    if stop:
        return None, stop
    _paths.ensure_scripts("skill_itr_workbook")
    import parse_gnucash as pg  # noqa: PLC0415
    start, end = pg.fy_window(fy)
    as_of = min(_today(), end)
    if as_of < start:
        return None, (f"FY {fy} has not started yet (it starts on {_fmt_date(start)}), so there is "
                      "nothing in the book to read. Nothing was filled.")
    return as_of, ""


def _tree_and_mapping(entity_key: str, book, as_of, *, keep_zero: bool = False):
    """ITR-30: the account tree worked out from the book up to ``as_of``, and the entity's mapping
    resolved against it. Read only."""
    import configs  # noqa: PLC0415
    import book_tree  # noqa: PLC0415
    import mapping as mapping_engine  # noqa: PLC0415

    tree = book_tree.tree_from_book(book, as_of, keep_zero=keep_zero)
    mapping_path = (
        _find_by_name(_config_mod.data_root_dir() / "itr" / "mappings", f"{entity_key}.mapping.yaml")
        if entity_key else None
    )
    known_paths = {n.guid: n.path for n in tree.all_nodes() if n.guid}
    loaded = (configs.load_mapping(mapping_path, known_paths=known_paths) if mapping_path is not None
              else configs.MappingLoadResult(entries={}, warnings=[]))
    return tree, mapping_engine.resolve_tree(tree, loaded)


def _handle_fill_from_book(entity_name: str, fy: str):
    """Fill the shared list from the dated advance-tax entries of the entity's
    registered book. Replaces only the lines filled from the book earlier;
    manual lines are never touched, and a book entry with the same date and
    amount as a manual line is skipped and reported.

    ITR-30: the account tree comes from the book itself (up to today, never past 31 March of the
    year), not from a balance-sheet export. Accounts that net to zero are kept, so an advance-tax
    account whose payments and refunds cancel out still has its dated lines filled."""
    fy = (fy or "").strip()
    no_change = (gr.update(), gr.update())  # box and state stay as they are
    if not fy:
        return ("Enter the financial year (YYYY-YY) first.", *no_change)
    paid = _paid_mod()
    root = str(_config_mod.data_root_dir())
    try:
        paid.paid_key(entity_name, fy)           # fail early on a name that cannot be a key
        entity_key = _sanitize_name(entity_name, what="Entity name")
    except ValueError as e:
        return (f"Error: {e}", *no_change)

    _paths.ensure_scripts("skill_itr_workbook")
    try:
        import parse_gnucash as pg
        import schedules as sch

        from . import _entity_book  # noqa: PLC0415

        as_of, why = _book_as_of(fy)
        if as_of is None:
            return (why, *no_change)
        terms = _terms_for(fy)        # a rules file with an impossible value stops here
        # Exact year only: resolve_for_ui returns "" rather than another year's book.
        book_path = _entity_book.resolve_for_ui(entity_key, fy)
        if not book_path:
            return (
                f"No book registered for {(entity_name or '').strip()} FY {fy}, so nothing was filled. "
                "Register one on the Entities tab, or enter the payments by hand.",
                gr.update(), gr.update(),
            )
        book = pg.parse_book(book_path)
        _tree, result = _tree_and_mapping(entity_key, book, as_of, keep_zero=True)
        book_lines = sch.build_advance_tax_payments(result.resolved, book, fy)
        fill = paid.fill_from_book(entity_name, fy, book_lines, data_root=root, terms=terms)
        lines = paid.load_paid(entity_name, fy, data_root=root)
    except Exception as e:
        return (f"Error filling from book: {e}", *no_change)

    note = (
        f"Filled from book: {len(fill.added)} line(s) now in the list"
        + (f", replacing {fill.replaced} earlier book line(s)" if fill.replaced else "")
        + f". Book read up to {_fmt_date(as_of)}."
    )
    if not book_lines:
        note += " The book has no dated advance-tax entry for this year."
    if terms.note():
        note += f" {terms.note()}"
    if fill.held:
        mid, last = terms.payment_window_parts()
        note += (
            f" {len(fill.held)} payment(s) are outside an instalment window ({mid}, or {last}) "
            "and are held, not counted: tick the ones that are advance tax in the Held box and press "
            "Save ticks."
            + (f" {fill.kept_ticks} earlier tick(s) kept." if fill.kept_ticks else "")
        )
    if fill.skipped:
        note += (
            " Skipped, because a manual line already has the same date and amount: "
            + ", ".join(f"{d.isoformat()} = {a:,.2f}" for (d, a) in fill.skipped) + "."
        )
    return _paid_outputs(entity_name, fy, lines, note)


# ---------------------------------------------------------------------------
# ITR-35: a book closed on 31 March.
# ---------------------------------------------------------------------------

def _read_book_before_close(book_path, year_key: str) -> tuple:
    """(book, warning, left-out line) for reading ``year_key`` from the book; a line is "" when it
    does not apply.

    GnuCash's Close Book books every income and expense account against capital on the last day of
    the year, so a closed year reads as zero. The entries carrying GnuCash's closing mark and dated
    that day are left out, the same as the ITR Workbook does. Entries without the mark are never
    left out by their shape; they are only warned about. Nothing is written to the book."""
    import book_tree  # noqa: PLC0415
    import parse_gnucash as pg  # noqa: PLC0415

    end = pg.fy_window(year_key)[1]
    day = end.strftime("%d-%m-%Y")
    book, closing = pg.parse_book_and_closing(book_path)
    book, n_left_out = book_tree.without_closing(book, closing, end)
    n_kept = book_tree.unmarked_closing_shaped(book, closing, end)
    n_other, other_days = book_tree.closing_on_other_days(book, closing, year_key)

    warning = left_out = ""
    if n_kept:
        one = n_kept == 1
        warning = (
            f"WARNING: {n_kept} entr{'y' if one else 'ies'} dated {day} "
            f"{'looks' if one else 'look'} like a year-end close typed by hand (an income or expense "
            f"account against capital) but {'carries' if one else 'carry'} no GnuCash closing mark, so "
            f"{'it was' if one else 'they were'} kept. If this is a close, the figures below read too low "
            "or zero: use last year's filed return instead."
        )
    if n_other:
        # AUD-25: a marked entry dated another day of the year stays in the book.
        named = ", ".join(_fmt_date(d) for d in other_days[:5])
        if len(other_days) > 5:
            named += f" and {len(other_days) - 5} more"
        one = n_other == 1
        other = (
            f"WARNING: {n_other} year-end closing entr{'y is' if one else 'ies are'} dated {named} and not "
            f"{_fmt_date(end)}, so {'it was' if one else 'they were'} kept. The figures below read too low "
            f"or zero: use last year's filed return instead, or set the entry's date to {_fmt_date(end)} in "
            "GnuCash."
        )
        warning = f"{other}\n\n{warning}" if warning else other
    if n_left_out:
        one = n_left_out == 1
        left_out = (
            f"The book is closed: {n_left_out} year-end closing entr{'y' if one else 'ies'} dated {day} "
            f"(GnuCash Close Book) {'was' if one else 'were'} left out, so income and expense read as they "
            "stood before the close."
        )
    return book, warning, left_out


# ---------------------------------------------------------------------------
# "Start from book" -- optional prefill, never required.
# ---------------------------------------------------------------------------

def _handle_prefill_from_book(
    fy: str, regime: str, status: str, entity_name: str, foreign_report=None,
):
    """Pre-fills the SAME editable form fields via advance_tax.from_book().
    Purely a convenience: any failure here leaves the manual form untouched
    and reports an error, it never blocks manual entry.

    ITR-30: there is no balance-sheet export any more. The account tree is worked out from the
    entity's registered book (`book_tree.tree_from_book`), read up to today but never past 31 March
    of the year (`_book_as_of`).
    The optional foreign broker report (2026-08-28) is a raw `gr.File` upload and its
    server-side path is resolved via `_find_in_upload_folder()` -- a directory WALK of
    Gradio's own managed upload root, never the client-echoed `.name` string
    joined onto a path (py/path-injection fix, same technique as
    `_find_by_name()`/`_find_in_upload_folder()`'s own docstrings explain).

    The GnuCash book is NOT a `gr.File` upload at all -- it is resolved
    through `ui/tabs/_entity_book.resolve_for_ui(entity_key, fy)` (exact year only), the same
    entity+FY -> registered-book lookup every other tab in this app already
    uses (see ui/tabs/_entity_book.py). A value drawn from that enumerated
    registry is not user-controlled taint: the entity_key has already been
    sanitized/validated against entities.yaml's own key set before it is
    ever used to index the registry, and the registry hands back a path it
    itself wrote, never a path built from unsanitized request data.

    `foreign_report`/`foreign_dividends_in_book` (2026-08-28): closes the
    seam advance_tax.py's own from_book() docstring left open -- this
    handler is now the first caller to pass them. Parsing follows agent.py's
    own convention (_build_and_write_workbook, foreign_report_xlsx branch):
    a bad/unreadable foreign report is reported in the status text and the
    prefill continues with foreign_report=None, it never raises and never
    blocks the book-figure prefill. foreign_dividends_in_book resolves
    per-AY exactly as the ITR workbook build does: AY from FY via
    agent._fy_to_ay, then entity.foreign_dividends_in_book_by_ay.get(ay,
    entity.foreign_dividends_in_book) -- falling back to the dataclass
    default (False) whenever no entity resolves at all (blank/invalid
    entity_key, or the key isn't in entities.yaml)."""
    fy = (fy or "").strip()
    if not fy:
        return (*[gr.update() for _ in _FORM_FIELDS], "Enter the financial year (YYYY-YY) before prefilling from a book.")

    # entity_name is free-text from the UI; sanitize first -- both the
    # mapping lookup and the book-registry lookup below key off this. An
    # entity name that fails validation just means no mapping/book lookup is
    # attempted -- this whole prefill step is optional, so we fall back to
    # no-mapping/no-book rather than raise.
    try:
        entity_key = _sanitize_name(entity_name, what="Entity name") if (entity_name or "").strip() else ""
    except ValueError:
        entity_key = ""

    _paths.ensure_scripts("skill_itr_workbook")
    foreign_lines: list[str] = []
    foreign_report_obj = None
    foreign_dividends_in_book = False
    try:
        import configs
        import parse_foreign as foreign_engine
        import parse_gnucash as pg
        import rules as rules_engine
        import schedules as sch

        from agents.skill_itr_workbook import agent as itr_agent  # noqa: PLC0415

        as_of, why = _book_as_of(fy)
        if as_of is None:
            return (*[gr.update() for _ in _FORM_FIELDS], why.replace("Nothing was filled.", "Nothing was prefilled."))

        book = None
        close_warning = close_left_out = ""
        if entity_key:
            from . import _entity_book  # noqa: PLC0415

            # Exact year only: resolve_for_ui returns "" rather than another year's book.
            book_path = _entity_book.resolve_for_ui(entity_key, fy)
            if book_path:
                book, close_warning, close_left_out = _read_book_before_close(book_path, fy)
        if book is None:
            who = (entity_name or "").strip() or "this entity"
            return (*[gr.update() for _ in _FORM_FIELDS],
                    f"No book registered for {who} FY {fy}, so nothing was prefilled. Register one on the "
                    "Entities tab, or enter the figures by hand.")
        tree, result = _tree_and_mapping(entity_key, book, as_of)
        node_by_guid = sch._node_by_guid(tree)

        overlay_dir = _config_mod.data_root_dir() / "itr" / "rules"
        rules = rules_engine.load_rules([overlay_dir, rules_engine.canonical_rules_dir()], fy)

        scrips = None
        scrips_path = _config_mod.data_root_dir() / "itr" / "scrips.yaml"
        if scrips_path.is_file():
            scrips = configs.load_scrips(scrips_path)
        fmv_tables = sch.load_fmv_tables()

        # Foreign broker report -- optional, same failure convention as
        # agent.py's own foreign_report_xlsx branch (_build_and_write_
        # workbook): resolve the upload's server-side path via
        # _find_in_upload_folder() (never the client-echoed .name joined
        # onto a path), parse it, and on ANY failure fall back to
        # foreign_report=None with the problem reported in the status text
        # -- this whole prefill step stays optional and must never raise.
        if foreign_report is not None:
            foreign_path = _find_in_upload_folder(
                foreign_report.name if hasattr(foreign_report, "name") else foreign_report
            )
            if foreign_path is None:
                foreign_lines.append(
                    "Foreign report: could not locate the uploaded file -- try re-uploading; "
                    "foreign dividends not applied."
                )
            else:
                try:
                    foreign_report_obj = foreign_engine.load_foreign_income_report(str(foreign_path))
                    for w in foreign_report_obj.warnings:
                        foreign_lines.append(f"Foreign report: {w}")
                except foreign_engine.ForeignReportError as e:
                    foreign_lines.append(
                        f"Foreign report: {foreign_path.name} unreadable ({e}) -- "
                        "foreign dividends not applied."
                    )

        # foreign_dividends_in_book resolves per-AY exactly as the ITR
        # workbook build does (agent.py _build_and_write_workbook): AY from
        # FY via _fy_to_ay, then the resolved entity's per-AY override,
        # falling back to its entity-level default. No entity resolves
        # (blank/invalid entity_key, or the key isn't in entities.yaml) ->
        # same default the dataclass itself uses (False) -- never a guessed
        # value.
        if foreign_report_obj is not None and entity_key:
            entities_path = _config_mod.data_root_dir() / "itr" / "entities.yaml"
            try:
                entities = configs.load_entities(entities_path)
            except Exception:
                entities = {}
            entity = entities.get(entity_key)
            if entity is not None:
                ay = itr_agent._fy_to_ay(fy)
                foreign_dividends_in_book = entity.foreign_dividends_in_book_by_ay.get(
                    ay, entity.foreign_dividends_in_book
                )

        input_data = _adv_mod().from_book(
            resolved=result.resolved, node_by_guid=node_by_guid, book=book, fy=fy,
            rules=rules, entity_name=entity_name or "Unnamed", regime=regime, status=status,
            dob=None, scrips=scrips, fmv_tables=fmv_tables,
            foreign_report=foreign_report_obj, foreign_dividends_in_book=foreign_dividends_in_book,
        )
    except Exception as e:
        return (*[gr.update() for _ in _FORM_FIELDS], f"Error prefilling from book: {e}")

    msg = (f"Prefilled from book for FY {fy} (book read up to {_fmt_date(as_of)}). "
           "Every field below is still editable.")
    if close_left_out:
        msg += " " + close_left_out
    if result.unmapped:
        msg += f" ({len(result.unmapped)} unmapped account(s) in the book were skipped -- see Review Mapping.)"
    # Foreign-dividend wording only appears when a foreign report was
    # actually parsed -- an unconditional line here would assert a flag
    # value for a run that had no foreign figures at all, the exact defect
    # #198 fixed on the OtherSources sheet (write_workbook.py).
    if foreign_report_obj is not None:
        if foreign_dividends_in_book:
            msg += (
                " Foreign broker dividends were **excluded** from the prefilled dividend figure "
                "above -- book already records them, so they are excluded here to avoid "
                "double-counting."
            )
        else:
            msg += (
                " Foreign broker dividends were **folded into** the prefilled dividend figure "
                "above -- book does not yet record them."
            )
    if foreign_lines:
        msg += "\n\n" + "\n".join(foreign_lines)
    if close_warning:
        msg = close_warning + "\n\n" + msg
    return (*_input_to_form(input_data)[:-len(_LY_FIELDS)], *_LY_NO_CHANGE, msg)


# ---------------------------------------------------------------------------
# ITR-28: start from last year's income.
# ---------------------------------------------------------------------------

def _accounts_return():
    from . import _accounts_return as m  # noqa: PLC0415
    _paths.ensure_scripts("skill_itr_workbook")
    return m


def _ly_mod():
    _paths.ensure_scripts("skill_itr_workbook")
    import advance_tax_last_year  # noqa: PLC0415
    return advance_tax_last_year


def _prior_fy(fy: str) -> str:
    """"2025-26" -> "2024-25"."""
    start = int(fy.split("-")[0]) - 1
    return f"{start}-{str(start + 1)[-2:]}"


_LY_NO_CHANGE = tuple(gr.update() for _ in _LY_FIELDS)


def _ly_refusal(msg: str):
    return (*[gr.update() for _ in _LY_FIELDS], msg)


def _ly_report(ly, flags: list, prior: str, source: str = "", note: str = "") -> str:
    """Which source each head came from, and what had no figure, in plain words."""
    mod = _ly_mod()
    src = source or ("the filed return" if ly.source == "return" else "the registered book")
    lines = [f"Last year ({prior}) read from **{src}**. Nothing was written to any book or return."]
    if note:
        lines.append(note)
    for h in _LY_HEADS:
        v = ly.heads.get(h)
        lines.append(
            f"- {mod.HEAD_LABELS[h]}: " + (f"{v:,.2f}" if v is not None else "**no figure -- left at 0**")
        )
    if flags:
        lines.append("")
        lines.extend(f"- Flag: {f}" for f in flags)
    return "\n".join(lines)


def _handle_fetch_last_year(return_file, entity_key, fy: str, regime: str):
    """Fills the last-year boxes of the form. Sources, in this order (ITR-30):
      1. a return uploaded in the box -- always wins, even when another one is found in Accounts;
      2. the filed return found in the entity's Accounts folder for last year (chosen by what is
         inside it, never by its name; two that pass fill nothing);
      3. the registered book of last year alone (account tree worked out from the book).
    Refuses (changes nothing) when an uploaded return is for another PAN or year. The result text
    says which source was used. Reads only: nothing is written to the return, the book, the
    Accounts folder or any estimate."""
    entity_key = (entity_key or "").strip()
    fy = (fy or "").strip()
    if not entity_key:
        return _ly_refusal("Pick an entity first.")
    err = _year_pick.check_chosen(fy) if fy else "Financial year is required"
    if err:
        return _ly_refusal(f"Financial year - {err}.")
    prior = _prior_fy(fy)
    stop = _year_stop(fy, prior)
    if stop:
        return _ly_refusal(stop)
    mod = _ly_mod()
    adv = _adv_mod()
    try:
        import configs  # noqa: PLC0415
        entities = configs.load_entities(_config_mod.data_root_dir() / "itr" / "entities.yaml")
    except Exception as e:
        return _ly_refusal(f"The entity record could not be read ({e}), so last year cannot be tied to a PAN.")
    entity = entities.get(entity_key)
    if entity is None:
        return _ly_refusal(f"Entity {entity_key!r} is not in the Entities list.")

    ly = None
    source = ""
    note = ""
    close_warning = close_left_out = ""
    if return_file is not None:
        path = _find_in_upload_folder(return_file.name if hasattr(return_file, "name") else return_file)
        if path is None:
            return _ly_refusal("Could not locate the uploaded return -- try re-uploading.")
        try:
            import filed_return  # noqa: PLC0415
            from agents.skill_ais_reconcile import reconcile_return as rr  # noqa: PLC0415
            fr = filed_return.parse_filed_return(path, entity_key)
        except Exception as e:
            return _ly_refusal(f"The return could not be read: {e}")
        problem = rr.check_return_guard(fr, getattr(entity, "pan", ""), prior)
        if problem:
            return _ly_refusal(problem.replace(" Return tie-out skipped.", "") + " Nothing was filled.")
        ly = mod.from_return(fr)
        source = "your upload"
    else:
        try:
            found = _accounts_return().find_return(
                entity_key, entity, prior, _config_mod.PORTABLE_CONFIG_PATH)
        except Exception as e:
            found = None
            note = f"The Accounts folder could not be searched ({e}), so the registered book was used."
        if found is not None and found.status == "many":
            return _ly_refusal(
                f"More than one return for {prior} was found in the Accounts folder: "
                + ", ".join(found.names)
                + ". Nothing was filled. Upload the one you want in the box above.")
        if found is not None and found.status == "one":
            ly = mod.from_return(found.fr)
            source = f"the filed return found in Accounts ({found.path.name})"
        elif found is not None:
            note = f"No return was used from Accounts: {found.why}. The registered book was used."

    if ly is None:
        from . import _entity_book  # noqa: PLC0415
        book_path = _entity_book.resolve_for_ui(entity_key, prior)
        if not book_path:
            return _ly_refusal(
                f"No return was found, and no book is registered for {entity.name} FY {prior}; nothing was filled. "
                "Upload last year's filed return (the ITR JSON) in the box above.")
        try:
            import parse_gnucash as pg  # noqa: PLC0415
            import rules as rules_engine  # noqa: PLC0415
            import schedules as sch  # noqa: PLC0415
            book, close_warning, close_left_out = _read_book_before_close(book_path, prior)
            _start, prior_end = pg.fy_window(prior)
            tree, result = _tree_and_mapping(entity_key, book, prior_end)
            rules = rules_engine.load_rules(
                [_config_mod.data_root_dir() / "itr" / "rules", rules_engine.canonical_rules_dir()], prior)
            ly = mod.from_book(result.resolved, sch._node_by_guid(tree), book, prior, rules, regime or "new")
            source = "the registered book"
        except Exception as e:
            return _ly_refusal(f"Last year's book could not be read: {e}")

    scratch = adv.EstimateInput(entity_name=entity_key, fy=fy, regime=regime or "new")
    flags = mod.apply(scratch, ly)
    report = _ly_report(ly, flags, prior, source, "\n".join(x for x in (note, close_left_out) if x))
    if close_warning:
        report = close_warning + "\n\n" + report
    return (*_ly_to_form(scratch), report)


# ---------------------------------------------------------------------------
# render()
# ---------------------------------------------------------------------------

def render(container_tab=None) -> None:
    # The usage guide (docs/guides/Advance-Tax-Guide.md), collapsed, as on every skill tab.
    _help.render_guide_panel(_help.ADVANCE_TAX_GUIDE)
    gr.Markdown(
        "## Advance Tax Estimator\n"
        "Manual entry works fully standalone -- no GnuCash book or mapping "
        "required. Both old and new regime are always computed side by side. "
        "**Capital gains** are always manual input and never projected; "
        "**advance tax paid** is one shared list per entity and year."
    )

    with gr.Row():
        # With a container tab the list is filled when the tab is first selected
        # (see container_tab.select below), so building the UI does not have to
        # import the estimator (and its schedules/tax_core imports).  Without
        # one there is no select hook, so fill the list now.
        estimate_dd = gr.Dropdown(
            choices=[("(new estimate)", "")] if container_tab is not None else _estimate_choices(),
            value="", label="Saved estimate", scale=3,
            interactive=True,
        )
        refresh_btn = gr.Button("Refresh", scale=1)
        load_btn = gr.Button("Load", scale=1)

    with gr.Row():
        with gr.Column():
            # UI-57: the entity comes first, from Entities. No typed names: a value that is not
            # in the list is refused by the dropdown itself (allow_custom_value=False).
            _entity_start = [] if container_tab is not None else _entity_choices()
            with gr.Row():
                entity_name = gr.Dropdown(
                    label="Entity", choices=_entity_start,
                    value=None, allow_custom_value=False, interactive=True, scale=5,
                )
                entity_refresh_btn = gr.Button("↻", scale=0, min_width=40)
            _no_entities_now = container_tab is None and not _entity_start
            entity_note_md = gr.Markdown(
                value=_NO_ENTITIES_NOTE if _no_entities_now else "", visible=_no_entities_now,
            )
            fy = _year_pick.year_dropdown("Financial year (YYYY-YY)", "fy_years", scale=1)
            regime = gr.Dropdown(choices=_REGIME_CHOICES, value="new", label="Display regime default", interactive=True)
            status = gr.Dropdown(choices=_STATUS_CHOICES, value="Individual", label="Status", interactive=True)
        with gr.Column():
            dob = gr.Textbox(label="Date of birth (YYYY-MM-DD, optional)", interactive=True)
            residency = gr.Textbox(label="Residency (optional)", interactive=True)
            as_of_start = _today().isoformat()
            as_of = gr.Textbox(label="As of (YYYY-MM-DD)", value=as_of_start, interactive=True)

    gr.Markdown(
        "### How the full year is worked out\n"
        "**Run-rate** is the original way: this year's actuals run on. **Last year's full year** starts "
        "each head from last year's figure (read below), scaled by that head's growth or decline %, then the "
        "one-off and change boxes below are applied. In that mode the TDS to date is **not used**: the "
        "full-year TDS is each type's rate x this year's figure for that income, plus TCS and any "
        "unassigned TDS at last year's amount. Capital gains are never filled from last year."
    )
    method = gr.Radio(choices=_METHOD_CHOICES, value="run_rate", label="Method for this estimate", interactive=True)
    with gr.Row():
        growth_pct = gr.Slider(
            minimum=-100, maximum=200, step=1, value=0, scale=4,
            label="All heads -- growth or decline on last year's figures, %",
            interactive=True,
        )
        apply_all_btn = gr.Button("Apply to all", scale=1)
    with gr.Accordion("Last year's figures (read the filed return, or last year's book)", open=False):
        gr.Markdown(
            "Upload last year's **filed return (ITR JSON)** if you have it; it is checked for this "
            "entity's PAN and last year's assessment year, and refused if it is another's, and it always "
            "wins. With no upload, the filed return found in this entity's Accounts folder for last year "
            "is used, and if there is none, last year's registered book. The result says which was used. "
            "All of it is only read. A head with no figure stays at 0 and is flagged -- it is never guessed."
        )
        ly_return_file = gr.File(label="Last year's filed return (ITR JSON)", file_types=[".json"], interactive=True)
        ly_fetch_btn = gr.Button("Read last year's figures")
        ly_report_md = gr.Markdown()
    ly_boxes: dict[str, gr.Number] = {}
    rate_boxes: dict[str, gr.Number] = {}
    growth_boxes: dict[str, gr.Number] = {}
    with gr.Row():
        for _t in _TDS_TYPES:
            with gr.Column(min_width=170):
                if _t in _LY_HEADS:
                    growth_boxes[f"growth_{_t}"] = gr.Number(
                        label=f"{_HEAD_LABELS[_t]} -- growth or decline %", value=0.0,
                        minimum=-100, maximum=200, interactive=True)
                rate_boxes[f"rate_{_t}"] = gr.Number(
                    label=f"{_TYPE_RATE_LABELS[_t]} -- rate % (last year's, editable)", value=0.0, interactive=True)
    with gr.Row():
        ly_tcs = gr.Number(label="TCS, last year's amount (counted as is)", value=0.0, interactive=True)
        ly_unassigned = gr.Number(
            label="TDS not assigned to a type, last year's amount (counted as is)", value=0.0, interactive=True)
        ly_sources = gr.Textbox(label="Where each last-year figure came from", lines=4, interactive=False)

    gr.Markdown(
        "### Recurring heads and TDS (actual to date, one-off, change)\n"
        "Each head runs on at its own pace: rest of year = (actual - one-off) x days remaining / "
        "days elapsed + change. **One-off** is the part of the actual that will not repeat; "
        "**change** is added (or, if negative, taken off) for the rest of the year. Leave both at 0 "
        "to run the head straight on. The full year is the actual plus the rest of the year, and the "
        "**full-year TDS** is what comes off the tax. Under the last-year method the **last year** box "
        "is the starting figure instead (editable), and one-off and change are taken off and added after."
    )
    head_boxes: dict[str, gr.Number] = {}
    for head in _HEAD_NAMES:
        with gr.Row():
            head_boxes[f"{head}_actual"] = gr.Number(label=f"{_HEAD_LABELS[head]} -- actual to date", value=0.0, interactive=True)
            head_boxes[f"{head}_one_off"] = gr.Number(label=f"{_HEAD_LABELS[head]} -- one-off", value=0.0, interactive=True)
            head_boxes[f"{head}_change"] = gr.Number(label=f"{_HEAD_LABELS[head]} -- change", value=0.0, interactive=True)
            if head in _LY_HEADS:
                ly_boxes[f"{head}_ly"] = gr.Number(label=f"{_HEAD_LABELS[head]} -- last year's full year", value=0.0, interactive=True)

    with gr.Row():
        other_sources_other = gr.Number(label="Other sources (dividend etc., actual to date only)", value=0.0, interactive=True)
        deductions_via = gr.Number(label="Chapter VI-A deductions (old regime only)", value=0.0, interactive=True)

    capital_gains_text = gr.Textbox(
        label="Capital gains -- actuals only, never projected "
        "(one 'amount, gain_type, sale_date, note' per line; gain_type is "
        "STCG_111A / LTCG_112A / OTHER; sale_date and note are optional)",
        lines=3, placeholder="150000, LTCG_112A, 2025-11-02, Infosys sale",
        interactive=True,
    )

    # ITR-34: the text names the dates of the picked year's rules file; with a container tab it is
    # filled when the tab is first selected, so building the UI does not import the estimator.
    paid_intro_md = gr.Markdown(
        _handle_year_texts(fy.value)[0] if container_tab is None else _paid_intro_md())
    paid_view_md = gr.Markdown()
    advance_tax_paid_text = gr.Textbox(
        label="Manual payments (one 'YYYY-MM-DD = amount' per line; a minus amount is a refund or reversal)",
        lines=3, placeholder="2025-09-10 = 25000",
        interactive=True,
    )
    with gr.Row():
        show_paid_btn = gr.Button("Show paid list")
        save_paid_btn = gr.Button("Save manual payments")
    held_cb = gr.CheckboxGroup(
        label="Held (outside an instalment window)", choices=[], value=[], visible=False,
        interactive=True,
        info=(_handle_year_texts(fy.value)[1]["info"] if container_tab is None else _held_info()),
    )
    save_ticks_btn = gr.Button("Save ticks")

    gr.Markdown(
        "### One-off items found in the book (suggestions)\n"
        "**Find one-off items** reads the entity's registered book up to today and lists income postings on "
        "salary, remuneration, rent and interest that look like one-offs: a posting that is the multiple or "
        "more of that head's usual posting, or the large limit or more on an account that does not post most "
        "months. Capital gains are not listed here. Nothing is ticked for you: tick the ones that will not "
        "repeat and press **Use ticked as one-off**, which sets each head's one-off box to its ticked total "
        "(replacing the box, so pressing twice changes nothing)."
    )
    with gr.Row():
        oneoff_multiple = gr.Number(label="Outlier multiple (times the usual posting)",
                                    value=_ONEOFF_MULTIPLE, interactive=True)
        oneoff_limit = gr.Number(label="Large limit (Rs)", value=_ONEOFF_LARGE_LIMIT, interactive=True)
        find_oneoff_btn = gr.Button("Find one-off items")
    oneoff_cb = gr.CheckboxGroup(
        label="One-off items found in the book", choices=[], value=[], visible=False, interactive=True,
        info="date | account path | head | amount | why",
    )
    use_oneoff_btn = gr.Button("Use ticked as one-off")
    oneoff_md = gr.Markdown()
    oneoff_found_state = gr.State(None)

    status_md = gr.Markdown()

    with gr.Row():
        save_name = gr.Textbox(label="Save as", scale=3, interactive=True)
        save_btn = gr.Button("Save estimate", scale=1)
        delete_btn = gr.Button("Delete (archive)", scale=1)

    compute_btn = gr.Button("Compute + build workbook", variant="primary")
    run_status_md = gr.Markdown()
    with gr.Row():
        download_btn = gr.DownloadButton("Download workbook", interactive=False)
        open_folder_btn = gr.Button("Open output folder")
    # gr.State, NOT a hidden gr.Textbox: a Textbox (even invisible=True) is
    # still part of the client-facing event payload, so its value is
    # attacker-controlled input as far as static path-injection analysis is
    # concerned (CodeQL py/path-injection flagged exactly this flowing into
    # _open_output_folder() -> _config_mod.open_in_file_manager()). A
    # gr.State's value is session-scoped server-side and is never part of
    # that payload -- the client cannot supply it -- so it is not a taint
    # source at all, not merely a sanitized one. See _handle_compute()'s
    # docstring for the corresponding return-value change this requires.
    out_path_state = gr.State("")
    # The pair the paid box was last filled for (server-side, like out_path_state).
    # Save manual payments refuses unless it matches the typed entity and year.
    paid_loaded_state = gr.State(None)
    # AUD-24: the date the app itself put into the "As of" box (None when the date is someone else's).
    as_of_own_state = gr.State(as_of_start)

    form_components = [
        entity_name, fy, regime, status, dob, residency, as_of,
        *(head_boxes[f"{h}_{box}"] for h in _HEAD_NAMES for box in ("actual", "one_off", "change")),
        other_sources_other, deductions_via, capital_gains_text,
        method, growth_pct, *(growth_boxes[f"growth_{h}"] for h in _LY_HEADS),
        *(ly_boxes[f"{h}_ly"] for h in _LY_HEADS),
        *(rate_boxes[f"rate_{t}"] for t in _TDS_TYPES), ly_tcs, ly_unassigned, ly_sources,
    ]
    assert len(form_components) == len(_FORM_FIELDS)

    with gr.Accordion("Start from book (optional -- pre-fills the fields above)", open=False):
        gr.Markdown(
            "Never required. Pre-fills the SAME editable fields above from the "
            "entity's **registered** GnuCash book, read up to today (never past "
            "31 March of the year). Register a book for this entity+FY once on the "
            "**Entities** tab to have it picked up here automatically; there is no "
            "book upload on this tab. This tab's Entity / FY "
            "fields above also locate a matching mapping file, if one exists "
            "(an unmapped or missing mapping still prefills, just with fewer "
            "accounts resolved). **Fill from book** uses the "
            "same inputs to fill the shared advance-tax-paid list from the "
            "book's dated advance-tax entries (a credit shows as a minus line)."
        )
        foreign_report_file = gr.File(
            label="Foreign broker consolidated report (optional -- only if this entity "
            "holds foreign broker investments)",
            file_types=[".xlsx"],
            interactive=True,
        )
        with gr.Row():
            prefill_btn = gr.Button("Prefill from book")
            fill_paid_btn = gr.Button("Fill from book")

    if container_tab is not None:
        container_tab.select(fn=lambda: gr.update(choices=_estimate_choices()), inputs=[], outputs=[estimate_dd])
        container_tab.select(fn=_handle_entity_refresh, inputs=[entity_name], outputs=[entity_name, entity_note_md])
        container_tab.select(fn=_handle_as_of_refresh, inputs=[as_of, as_of_own_state],
                             outputs=[as_of, as_of_own_state])
    entity_refresh_btn.click(fn=_handle_entity_refresh, inputs=[entity_name], outputs=[entity_name, entity_note_md])

    refresh_btn.click(fn=lambda: gr.update(choices=_estimate_choices()), inputs=[], outputs=[estimate_dd])
    load_btn.click(
        fn=_handle_load_for_box, inputs=[estimate_dd, as_of_own_state],
        outputs=[*form_components, status_md, as_of_own_state],
    ).then(
        fn=_handle_show_paid_if_loaded, inputs=[entity_name, fy],
        outputs=[paid_view_md, advance_tax_paid_text, paid_loaded_state],
    ).then(fn=_handle_held_boxes, inputs=[entity_name, fy, paid_loaded_state], outputs=[held_cb]
    ).then(fn=_handle_year_texts, inputs=[fy], outputs=[paid_intro_md, held_cb])

    save_btn.click(fn=_handle_save, inputs=[save_name, *form_components], outputs=[status_md])
    delete_btn.click(fn=_handle_delete, inputs=[estimate_dd], outputs=[status_md, estimate_dd])

    compute_btn.click(
        fn=_handle_compute, inputs=[*form_components, advance_tax_paid_text, paid_loaded_state],
        outputs=[run_status_md, download_btn, out_path_state],
    )
    open_folder_btn.click(fn=_open_output_folder, inputs=[out_path_state], outputs=[])

    apply_all_btn.click(
        fn=_apply_growth_to_all, inputs=[growth_pct],
        outputs=[growth_boxes[f"growth_{h}"] for h in _LY_HEADS],
    )

    ly_fetch_btn.click(
        fn=_handle_fetch_last_year,
        inputs=[ly_return_file, entity_name, fy, regime],
        outputs=[*form_components[-len(_LY_FIELDS):], ly_report_md],
    )

    prefill_btn.click(
        fn=_handle_prefill_for_box,
        inputs=[fy, regime, status, entity_name, foreign_report_file, as_of_own_state],
        outputs=[*form_components, status_md, as_of_own_state],
    )

    find_oneoff_btn.click(
        fn=_handle_find_oneoff, inputs=[entity_name, fy, oneoff_multiple, oneoff_limit],
        outputs=[oneoff_cb, oneoff_md, oneoff_found_state],
    )
    use_oneoff_btn.click(
        fn=_handle_use_oneoff, inputs=[entity_name, fy, oneoff_cb, oneoff_found_state],
        outputs=[*(head_boxes[f"{h}_one_off"] for h in _ONEOFF_HEADS), oneoff_md],
    )

    paid_outputs = [paid_view_md, advance_tax_paid_text, paid_loaded_state]
    held_in, held_out = [entity_name, fy, paid_loaded_state], [held_cb]
    show_paid_btn.click(fn=_handle_show_paid, inputs=[entity_name, fy], outputs=paid_outputs).then(
        fn=_handle_held_boxes, inputs=held_in, outputs=held_out)
    save_paid_btn.click(
        fn=_handle_save_manual, inputs=[entity_name, fy, advance_tax_paid_text, paid_loaded_state],
        outputs=paid_outputs,
    ).then(fn=_handle_held_boxes, inputs=held_in, outputs=held_out)
    fill_paid_btn.click(
        fn=_handle_fill_from_book, inputs=[entity_name, fy], outputs=paid_outputs,
    ).then(fn=_handle_held_boxes, inputs=held_in, outputs=held_out)
    save_ticks_btn.click(
        fn=_handle_save_ticks, inputs=[entity_name, fy, held_cb, paid_loaded_state], outputs=paid_outputs,
    ).then(fn=_handle_held_boxes, inputs=held_in, outputs=held_out)
    # Picking an entity sets Status and Date of birth from its record (or back to their defaults),
    # then reloads the paid view and box for the new pair. `input` fires only for a pick by the
    # user, so Load of a saved estimate keeps that estimate's own Status and Date of birth.
    entity_name.input(
        fn=_handle_entity_pick, inputs=[entity_name], outputs=[status, dob, entity_note_md],
    ).then(
        fn=_handle_refresh_paid, inputs=[entity_name, fy, paid_loaded_state], outputs=paid_outputs,
    ).then(fn=_handle_held_boxes, inputs=held_in, outputs=held_out)
    # The year is a drop-down (UI-58): reload the paid view and box after a pick and after a typed
    # "Other" year (not on every change), so the box never holds another pair's lines.
    for _ev in fy.year_events:
        _ev.then(fn=_handle_refresh_paid, inputs=[entity_name, fy, paid_loaded_state], outputs=paid_outputs
                 ).then(fn=_handle_held_boxes, inputs=held_in, outputs=held_out)
        _ev.then(fn=_handle_year_texts, inputs=[fy], outputs=[paid_intro_md, held_cb])
    # ITR-34: the same when the tab is opened.
    if container_tab is not None:
        container_tab.select(fn=_handle_year_texts, inputs=[fy], outputs=[paid_intro_md, held_cb])
