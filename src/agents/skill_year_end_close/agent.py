"""
agent.py -- Year-End Close. DIRECT mode, no LLM, no network.

One entity and one closing FY per run; one step per run. Steps:
  1 copy the final unclosed book from the GnuCash year folder to the Drive
    year folder (same filename), with its learned-rules files;
  2 carry it into the next year: GnuCash folder, derived filename, the
    learned-rules files, registry entry, Drive folder and a shortcut to the new book;
  3 the user closes the books in GnuCash (this skill touches no book);
  4 check, read-only, that the NEW book is closed for the closing FY;
  5 list what can be cleaned up and write a Recycle Bin script for the user.

Hard rules (each has a negative test):
  * Nothing is ever deleted, moved, overwritten or renamed. A .gnucash file
    is only copied or read, never written.
  * Paths come only from configuration (the entity's folder name and the two
    year-end roots) and the book registry. Nothing is inferred from names and
    no shortcut is followed to find a book.
  * Any .LCK file in the source or target GnuCash folder stops the run.
  * One entity's run never reads or touches another entity's folders or
    registry entry.
  * The year is not marked done until step 4 passes.
"""
from __future__ import annotations

import filecmp
import json
import os
import re
import shutil
from datetime import datetime
from pathlib import Path

from agents import fin_year
from agents.outputs import ReplyWithOutputs, extra_output
from agents.skill_year_end_close import cleanup, closing_check, shortcuts

STEP_NAMES = {
    0: "Show where this year-end run stands",
    1: "Copy the final book to the Drive year folder",
    2: "Carry the book into the next year",
    3: "Close the books in GnuCash (you do this)",
    4: "Check the new book is closed",
    5: "List what can be cleaned up",
}

_FY_RE = re.compile(r"^(\d{4})-(\d{2})$")
_PAIR_RE = re.compile(r"(?<!\d)(\d{2})(\d{2})(?!\d)")


class Stop(Exception):
    """A step cannot go on. The message is shown to the user as is."""


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------

def _norm(p) -> str:
    return os.path.normcase(os.path.normpath(str(p)))


def parse_fy(fy: str) -> tuple[int, int]:
    """'2025-26' -> (2025, 2026). Raises Stop on anything else."""
    m = _FY_RE.match((fy or "").strip())
    if not m or int(m.group(2)) != (int(m.group(1)) + 1) % 100:
        raise Stop(f"The closing year '{fy}' is not a financial year like 2025-26.")
    start = int(m.group(1))
    return start, start + 1


def fy_label(start: int) -> str:
    return f"{start}-{str(start + 1)[-2:]}"


def derive_next_name(filename: str, start: int) -> str:
    """Move the single year pair in `filename` on by one year (2526 -> 2627).
    Zero or several pairs, or a pair that is not the closing year's, stop."""
    pairs = [m for m in _PAIR_RE.finditer(filename)
             if int(m.group(2)) == (int(m.group(1)) + 1) % 100]
    if len(pairs) != 1:
        raise Stop(
            f"The book name '{filename}' has {len(pairs)} year pairs (like 2526); "
            "exactly one is needed to work out the next year's name. "
            "Nothing was copied. Tell me the name to use.")
    m = pairs[0]
    expect = f"{start % 100:02d}{(start + 1) % 100:02d}"
    if m.group(0) != expect:
        raise Stop(
            f"The year pair in '{filename}' ({m.group(0)}) is not the closing year's "
            f"({expect}). Nothing was copied. Tell me the name to use.")
    nxt = f"{(start + 1) % 100:02d}{(start + 2) % 100:02d}"
    return filename[:m.start()] + nxt + filename[m.end():]


def _lock_files(folder: Path) -> list[Path]:
    try:
        if folder.is_dir():
            return [p for p in folder.iterdir() if p.is_file() and p.name.lower().endswith(".lck")]
    except OSError:
        pass
    return []


def _same_bytes(a: Path, b: Path) -> bool:
    return a.is_file() and b.is_file() and filecmp.cmp(str(a), str(b), shallow=False)


def _safe_copy(src: Path, dst: Path) -> None:
    """Copy src to a NEW file dst. Exclusive create: an existing dst is never
    written to. The source is opened read-only."""
    with open(src, "rb") as fin, open(dst, "xb") as fout:
        shutil.copyfileobj(fin, fout)
    shutil.copystat(src, dst)
    if not _same_bytes(src, dst):
        raise Stop(f"The copy at {dst} does not match the original. "
                   "Nothing was removed; check that file before going on.")


# ---------------------------------------------------------------------------
# YE-05: the learned-rules files that sit beside a book
# ---------------------------------------------------------------------------

def _sidecars(book: Path) -> list[tuple]:
    """[(label, path, counter)] for the two learned-rules files of *book*: the mapping
    rules and the 26AS learnings. The paths come from the two modules that own them."""
    from agents import _paths  # noqa: PLC0415
    from agents.skill_gnucash_account_mapper import persistent_rules  # noqa: PLC0415
    _paths.ensure_scripts("skill_26as_journal")
    import tds_learnings  # noqa: PLC0415

    def count_rules(p: Path):
        import yaml  # noqa: PLC0415
        try:
            data = yaml.safe_load(p.read_text(encoding="utf-8"))
        except Exception:
            return None
        if not isinstance(data, dict):
            return None
        return {str(k): len(v) for k, v in data.items() if isinstance(v, list)}

    def count_learnings(p: Path):
        return len(tds_learnings._load_raw_rows(p))

    return [("mapping rules", Path(persistent_rules.rules_path(str(book))), count_rules),
            ("26AS learnings", Path(tds_learnings.learnings_path(str(book))), count_learnings)]


def _stamped_name(src: Path, folder: Path) -> Path:
    stamp = datetime.now().strftime("%Y%m%d%H%M%S")
    n, cand = 0, folder / f"{src.stem}.{stamp}{src.suffix}"
    while cand.exists():
        n += 1
        cand = folder / f"{src.stem}.{stamp}-{n}{src.suffix}"
    return cand


def _copy_sidecars_to_drive(c: "Ctx") -> list[str]:
    """Step 1: copy each learned-rules file beside the book to the Drive year folder.
    Absent there: copy. Identical: skip. Different: a time-stamped copy beside it,
    never an overwrite. Missing at the source: nothing is copied or created."""
    lines = []
    for label, src, _count in _sidecars(c.book):
        if not src.is_file():
            lines.append(f"- {label}: none beside the book ({src.name}); nothing copied")
            continue
        tgt = c.drive_dir / src.name
        if not tgt.exists():
            _safe_copy_file(src, tgt)
            lines.append(f"- {label}: copied to {tgt}")
        elif _same_bytes(src, tgt):
            lines.append(f"- {label}: the Drive folder already holds an identical copy; skipped")
        else:
            alt = _stamped_name(src, c.drive_dir)
            _safe_copy_file(src, alt)
            lines.append(f"- {label}: {tgt.name} is already there and differs; "
                         f"left as it is, this one copied as {alt.name}")
    return lines


def _carry_sidecars(c: "Ctx", new_book: Path) -> tuple[list[str], list[str]]:
    """Step 2: copy each learned-rules file into the new book's folder under the new
    book's year-less name. Never overwritten: a different file already there is left
    alone and reported. After each copy the rule counts are re-read and compared."""
    done, warnings = [], []
    for (label, src, count), (_l, tgt, _c) in zip(_sidecars(c.book), _sidecars(new_book)):
        if not src.is_file():
            done.append(f"- {label}: none beside the old book; nothing to carry")
            continue
        if _norm(src) == _norm(tgt):
            done.append(f"- {label}: the new book uses the same file; nothing to copy")
            continue
        if tgt.exists():
            if not _same_bytes(src, tgt):
                warnings.append(f"- WARNING, {label}: {tgt} is already there and differs from the "
                                f"old book's file. It was left as it is, not overwritten.")
                continue
            done.append(f"- {label}: already there and identical: {tgt}")
        else:
            _safe_copy_file(src, tgt)
            done.append(f"- {label}: copied to {tgt}")
        if count(src) != count(tgt):
            raise Stop(f"The {label} file at {tgt} does not hold the same rule counts as the "
                       f"original ({count(src)} against {count(tgt)}). Nothing was removed; "
                       "look at both files before going on. The step is not done.")
    return done, warnings


def _safe_copy_file(src: Path, dst: Path) -> None:
    """Copy a learned-rules file (never a book) to a NEW file dst. Exclusive create:
    an existing dst is never written to. The source is opened read-only."""
    with open(src, "rb") as fin, open(dst, "xb") as fout:
        shutil.copyfileobj(fin, fout)
    shutil.copystat(src, dst)
    if not _same_bytes(src, dst):
        raise Stop(f"The copy at {dst} does not match the original. "
                   "Nothing was removed; check that file before going on.")


# ---------------------------------------------------------------------------
# run state
# ---------------------------------------------------------------------------

def _state_file(state_dir: Path, entity_key: str, fy: str) -> Path:
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", entity_key)
    return Path(state_dir) / f"{safe}__{fy}.json"


def load_state(state_dir, entity_key: str, fy: str) -> dict:
    f = _state_file(Path(state_dir), entity_key, fy)
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("steps"), dict):
            data.setdefault("done", False)
            return data
    except (OSError, ValueError):
        pass
    return {"entity": entity_key, "fy": fy, "steps": {}, "done": False}


def save_state(state_dir, entity_key: str, fy: str, state: dict) -> None:
    f = _state_file(Path(state_dir), entity_key, fy)
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(state, indent=2, sort_keys=True), encoding="utf-8")


def _mark(state: dict, step: int, passed: bool) -> None:
    state["steps"][str(step)] = {"passed": passed, "at": datetime.now().isoformat(timespec="seconds")}
    if step == 4:
        state["done"] = bool(passed)


def _passed(state: dict, step: int) -> bool:
    return bool(state["steps"].get(str(step), {}).get("passed"))


# ---------------------------------------------------------------------------
# the context: everything comes from config and the registry
# ---------------------------------------------------------------------------

class Ctx:
    pass


def _registry():
    from agents import _paths  # noqa: PLC0415
    _paths.ensure_scripts("skill_itr_workbook")
    import configs  # noqa: PLC0415
    from ui import _book_registry as reg  # noqa: PLC0415
    return configs, reg


def build_ctx(entity_key: str, closing_fy: str, entities_path, settings_path) -> Ctx:
    configs, reg = _registry()
    start, end = parse_fy(closing_fy)
    c = Ctx()
    c.entity, c.fy, c.start, c.end = entity_key, fy_label(start), start, end
    c.next_fy = fy_label(start + 1)
    c.reg, c.entities_path = reg, Path(entities_path)

    try:
        entities = configs.load_entities(c.entities_path)
    except Exception:
        raise Stop("The entities file could not be read. Nothing was created.")
    profile = entities.get(entity_key)
    if profile is None:
        raise Stop("That entity is not in the entities file. Nothing was created.")

    # No registered book for the closing year: not part of year-end.
    book_raw = reg.list_books(entity_key, entities_path=c.entities_path).get(c.fy)
    if not book_raw:
        raise Stop(f"No books - not part of year-end. This entity has no registered book for "
                   f"{c.fy}. Nothing was created.")

    roots = configs.read_year_end_roots(settings_path)
    missing = []
    # YE-02: a filled Folder name wins; a blank one falls back to the entity key,
    # as it is (worked out here at run time, never written to entities.yaml).
    # The "registered book is inside the expected folder" check below is what
    # makes a wrong fallback safe: nothing is copied or created before it.
    effective, name_problem = configs.effective_folder_name(entity_key, profile.folder_name)
    if name_problem:
        missing.append(name_problem)
    for key, label in (("drive_accounts_root", "the Drive accounts root"),
                       ("gnucash_profile_root", "the GnuCash profile root")):
        if not roots.get(key) or configs.check_root_folder(roots[key]):
            missing.append(f"{label} (Entities screen, year-end folders)")
    if missing:
        raise Stop("Year-end cannot start: " + "; ".join(missing)
                   + " is not set or not valid. Nothing was created.")

    c.folder = effective
    c.drive_root, c.gnc_root = Path(roots["drive_accounts_root"]), Path(roots["gnucash_profile_root"])
    c.gnc_dir = c.gnc_root / f"{start}{end}" / c.folder
    c.next_gnc_dir = c.gnc_root / f"{start + 1}{end + 1}" / c.folder
    c.drive_dir = c.drive_root / c.fy / c.folder
    c.next_drive_dir = c.drive_root / c.next_fy / c.folder

    c.book = Path(book_raw)
    if _norm(c.book.parent) != _norm(c.gnc_dir):
        raise Stop(f"The registered {c.fy} book is not inside the expected GnuCash folder "
                   f"({c.gnc_dir}). Fix the registry or the folder first. Nothing was changed.")
    if not c.book.is_file():
        raise Stop(f"The registered {c.fy} book file is not there ({c.book}). Nothing was changed.")
    return c


def _guard_locks(*folders: Path) -> None:
    for f in folders:
        locks = _lock_files(f)
        if locks:
            names = ", ".join(p.name for p in locks)
            raise Stop(f"A lock file ({names}) is in {f}: a book there is open in GnuCash. "
                       "Close GnuCash, then run this step again. Nothing was changed.")


# ---------------------------------------------------------------------------
# the steps
# ---------------------------------------------------------------------------

def step1(c: Ctx, state: dict) -> str:
    _guard_locks(c.gnc_dir, c.next_gnc_dir)
    if not c.drive_dir.is_dir():
        raise Stop(f"The Drive year folder is not there ({c.drive_dir}). Create it, or check the "
                   "Drive accounts root. Nothing was copied.")
    dest = c.drive_dir / c.book.name
    if dest.exists():
        if _same_bytes(c.book, dest):
            extra = _copy_sidecars_to_drive(c)
            _mark(state, 1, True)
            return (f"Step 1 done: the Drive folder already holds an identical copy.\n\n- {dest}"
                    + "\n" + "\n".join(extra))
        raise Stop(f"{dest} is already there and is NOT identical to the book. "
                   "Nothing was overwritten. Look at both files and decide. "
                   "If an earlier copy was interrupted, recycle that file and re-run.")
    _safe_copy(c.book, dest)
    extra = _copy_sidecars_to_drive(c)
    _mark(state, 1, True)
    return (f"Step 1 done: the final book is copied to the Drive year folder.\n\n"
            f"- From: {c.book}\n- To: {dest}\n"
            + "\n".join(extra) + "\n\n"
            "The old Drive shortcut is left as it is.")


def step2(c: Ctx, state: dict) -> str:
    if not _passed(state, 1):
        raise Stop("Run step 1 first.")
    _guard_locks(c.gnc_dir, c.next_gnc_dir)
    new_name = derive_next_name(c.book.name, c.start)
    new_book = c.next_gnc_dir / new_name
    new_lnk = c.next_drive_dir / (new_name + ".lnk")
    for root, label in ((c.gnc_root, "GnuCash profile root"), (c.drive_root, "Drive accounts root")):
        if not root.is_dir():
            raise Stop(f"The {label} folder is not there ({root}). Nothing was created.")

    # Check every stop condition before anything is created.
    if new_book.exists() and not _same_bytes(c.book, new_book):
        if _passed(state, 2):
            # YE-06: step 2 already carried this book over, so the difference is the work done
            # in the new book since (the close). Never suggest throwing that away.
            raise Stop(f"The {c.next_fy} book was already carried over for {c.fy} and has changed "
                       f"since ({new_book}). Nothing was changed. If you have closed the books in "
                       "it, press the check button on the You card.")
        raise Stop(f"{new_book} is already there and differs from the closing book. "
                   "Nothing was overwritten. Look at both files and decide. "
                   "If an earlier copy was interrupted, recycle that file and re-run.")
    registered = c.reg.list_books(c.entity, entities_path=c.entities_path).get(c.next_fy)
    if registered and _norm(registered) != _norm(new_book):
        raise Stop(f"{c.next_fy} is already registered to a different book ({registered}). "
                   "Nothing was changed.")
    lnk_exists = new_lnk.exists()
    if lnk_exists:
        target = shortcuts.read_shortcut_target(new_lnk)
        if _norm(target) != _norm(new_book):
            raise Stop(f"{new_lnk} is already there and points somewhere else. "
                       "It was left untouched. Look at it and decide.")

    done = []
    c.next_gnc_dir.mkdir(parents=True, exist_ok=True)
    if new_book.exists():
        done.append(f"- GnuCash: the new book was already there and is identical: {new_book}")
    else:
        _safe_copy(c.book, new_book)
        done.append(f"- GnuCash: copied the book to {new_book}")
    side_done, side_warn = _carry_sidecars(c, new_book)
    done.extend(side_done)
    if registered:
        done.append(f"- Registry: {c.next_fy} was already registered to it")
    else:
        c.reg.set_book(c.entity, c.next_fy, new_book, entities_path=c.entities_path)
        done.append(f"- Registry: {c.next_fy} now points at the new book")
    c.next_drive_dir.mkdir(parents=True, exist_ok=True)
    if lnk_exists:
        done.append(f"- Drive: the shortcut was already there and points at the new book: {new_lnk}")
    else:
        shortcuts.create_shortcut(new_lnk, new_book)
        done.append(f"- Drive: shortcut created: {new_lnk}")
    _mark(state, 2, True)
    head = "Step 2 done." if not side_warn else "Step 2 done, with a warning."
    return head + "\n\n" + "\n".join(done + side_warn)


def _close_day(c: Ctx) -> str:
    """"31 March": the last day of the closing year, from the shared year rule."""
    return fin_year.day_month_text(fin_year.year_end(c.end - 1))


def _close_date(c: Ctx) -> str:
    """"31 March 2026": the closing day with its year, both from the shared year rule."""
    last = fin_year.year_end(c.end - 1)
    return f"{fin_year.day_month_text(last)} {last.year}"


def step3(c: Ctx, state: dict) -> str:
    if not _passed(state, 2):
        raise Stop("Run step 2 first.")
    new_book = _new_book(c)
    _mark(state, 3, True)
    return ("Step 3 is yours. This skill changes nothing here.\n\n"
            f"1. Open the NEW year's book in GnuCash: {new_book}\n"
            f"2. Run the {_close_day(c)} close for {c.fy} in that book, then save and close GnuCash.\n"
            "3. Come back and run step 4.\n\n"
            "Do not close the old year's book.")


def _new_book(c: Ctx) -> Path:
    raw = c.reg.list_books(c.entity, entities_path=c.entities_path).get(c.next_fy)
    if not raw:
        raise Stop(f"{c.next_fy} has no registered book. Run step 2 first.")
    book = Path(raw)
    if _norm(book.parent) != _norm(c.next_gnc_dir):
        raise Stop(f"The registered {c.next_fy} book is not inside the expected GnuCash folder "
                   f"({c.next_gnc_dir}). Nothing was changed.")
    if not book.is_file():
        raise Stop(f"The registered {c.next_fy} book file is not there ({book}).")
    return book


def step4(c: Ctx, state: dict) -> str:
    if not _passed(state, 2):
        raise Stop("Run step 2 first.")
    _guard_locks(c.gnc_dir, c.next_gnc_dir)
    book = _new_book(c)
    res = closing_check.check_closed(book, c.end)
    if res.ok:
        _mark(state, 4, True)
        return (f"Step 4 passed: the new book is closed for {c.fy}.\n\n"
                f"- Income and Expense accounts are all zero at {_close_date(c)}.\n"
                f"- Closing entries found dated {_close_date(c)}: {res.closing_entries}.\n\n"
                f"{c.fy} is now marked done. You can now list what can be cleaned up (Part 2).")
    _mark(state, 4, False)
    lines = [f"FAIL: step 4 did not pass. {c.fy} is NOT marked done.", ""]
    lines += [f"- {f}" for f in res.failed]
    if res.note:
        lines.append(f"- {res.note}")
    if res.income_nonzero:
        lines += ["", "Income accounts not at zero:"] + [f"- {p}" for p in res.income_nonzero]
    if res.expense_nonzero:
        lines += ["", "Expense accounts not at zero:"] + [f"- {p}" for p in res.expense_nonzero]
    lines += ["", f"Run the {_close_day(c)} close in the new book, save, shut GnuCash, "
              "and press Check again."]
    return "\n".join(lines)


def _ps_quote(text: str) -> str:
    """A PowerShell single-quoted literal: nothing inside is expanded; a ' is doubled."""
    return "'" + text.replace("'", "''") + "'"


def step5(c: Ctx, state: dict, output_path: str) -> str:
    if not _passed(state, 4) or not state.get("done"):
        raise Stop("Step 4 has not passed, so nothing is offered for clean-up yet.")
    _guard_locks(c.gnc_dir, c.next_gnc_dir)
    items = cleanup.list_cleanup(c.gnc_dir, c.book, c.drive_dir)
    lines = [f"Step 5: clean-up list for {c.fy}. Nothing has been deleted.", ""]
    if not items:
        lines.append("There is nothing to clean up.")
        return "\n".join(lines)
    lines.append("| What | Path | Size (bytes) | Date |")
    lines.append("|---|---|---|---|")
    lines += [f"| {i.kind} | {i.path} | {i.size} | {i.modified} |" for i in items]
    lines += ["", f"The final book is kept: {c.book}", ""]
    usable = [i for i in items if cleanup.script_safe(i)]
    skipped = [i for i in items if not cleanup.script_safe(i)]
    script_path = Path(os.path.abspath(output_path)).with_name(Path(output_path).stem + "-cleanup.ps1")
    script_path.write_bytes(cleanup.build_script(usable).encode("ascii"))
    lines.append(f"Recycle Bin script (you run it; each file goes to the Recycle Bin): {script_path}")
    if usable:
        lines += ["", "To run it, open Windows PowerShell and paste these two lines (no download needed):",
                  "", "```", f"cd {_ps_quote(str(script_path.parent))}",
                  f"powershell -NoProfile -ExecutionPolicy Bypass -File {_ps_quote('.' + chr(92) + script_path.name)}",
                  "```", "", "You should see one Recycled line per file."]
    if skipped:
        lines += ["", "Not in the script - recycle by hand (the path has characters the script cannot hold safely):",
                  "", "| What | Path | Size (bytes) | Date |", "|---|---|---|---|"]
        lines += [f"| {i.kind} | {i.path} | {i.size} | {i.modified} |" for i in skipped]
    return ReplyWithOutputs("\n".join(lines),
                            [extra_output("cleanup_script", script_path, "Recycle Bin script")])


def status(c: Ctx, state: dict) -> str:
    lines = [f"Year-end for {c.fy}: {'DONE' if state.get('done') else 'not done yet'}.", ""]
    for n in range(1, 6):
        s = state["steps"].get(str(n))
        mark = "not run" if not s else ("passed" if s["passed"] else "did not pass")
        lines.append(f"{n}. {STEP_NAMES[n]}: {mark}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# entry point
# ---------------------------------------------------------------------------

def _step_number(step) -> int:
    m = re.match(r"\s*(\d)", str(step or ""))
    n = int(m.group(1)) if m else -1
    if n not in STEP_NAMES:
        raise Stop("Pick a step (0 to 5).")
    return n


def run(
    entity_key: str,
    closing_fy: str,
    step: str,
    output_path: str,
    entities_path: str = "Data/itr/entities.yaml",
    settings_path: str = "Data/settings/config.yaml",
    state_dir: str = "Data/year_end",
    config_path: str = "",
    model_override: str = None,
) -> str:
    """Run ONE step of the year-end close for one entity and one closing FY.
    The reply is also written to output_path (the report)."""
    try:
        n = _step_number(step)
        if not (entity_key or "").strip():
            raise Stop("Pick an entity.")
        ctx = build_ctx(entity_key.strip(), closing_fy, entities_path, settings_path)
        state = load_state(state_dir, ctx.entity, ctx.fy)
        if n == 0:
            reply = status(ctx, state)
        else:
            if n == 5:
                reply = step5(ctx, state, output_path)
            else:
                reply = {1: step1, 2: step2, 3: step3, 4: step4}[n](ctx, state)
            save_state(state_dir, ctx.entity, ctx.fy, state)
    except Stop as stop:
        reply = f"Stopped. {stop}"
    except fin_year.YearRuleError as exc:
        reply = f"ERROR: {exc}"
    except OSError as exc:
        reply = f"Stopped. A file operation failed ({type(exc).__name__}). Nothing was removed. Check the folders and run the step again."
    try:
        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        Path(output_path).write_text(str(reply), encoding="utf-8")
    except OSError:
        pass
    return reply
