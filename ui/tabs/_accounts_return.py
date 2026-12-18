"""
ui/tabs/_accounts_return.py -- ITR-30: find last year's filed return in the entity's Accounts folder.

Read only: nothing is written, moved or created there. The folder is the one Year-End Close uses
(``configs.entity_accounts_folder``: <Drive accounts root>/<year>/<folder name or entity key>); a
sibling entity's folder is never looked at.

A file is chosen ONLY by what is inside it, never by its name: it must parse as a filed return and
pass the same guard the upload path uses (``check_return_guard``: the entity's PAN and the right
assessment year). Limits keep a big or odd folder harmless: a few levels of sub-folders, a cap on the
number of JSON files looked at, and a cap on a file's size. Links are not followed.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

MAX_DEPTH = 3                    # sub-folder levels below the entity's folder
MAX_FILES = 60                   # JSON files looked at in one search
MAX_BYTES = 5 * 1024 * 1024      # a larger file is skipped


@dataclass
class Found:
    status: str                              # "one" | "many" | "none"
    fr: object = None                        # the parsed return, when status == "one"
    path: Path | None = None
    names: list[str] = field(default_factory=list)   # file names that passed (status "many"/"one")
    why: str = ""                            # a plain reason, when status == "none"


def _json_files(folder: Path) -> tuple[list[Path], bool]:
    """Up to MAX_FILES .json files under ``folder`` (sorted, shallow first), and whether the cap cut the list."""
    out: list[Path] = []
    cut = False
    level = [folder]
    for depth in range(MAX_DEPTH + 1):
        nxt: list[Path] = []
        for d in level:
            try:
                entries = sorted(os.scandir(d), key=lambda e: e.name.lower())
            except OSError:
                continue
            for e in entries:
                try:
                    if e.is_symlink():
                        continue
                    if e.is_dir(follow_symlinks=False):
                        if depth < MAX_DEPTH:
                            nxt.append(Path(e.path))
                    elif e.is_file(follow_symlinks=False) and e.name.lower().endswith(".json"):
                        if len(out) >= MAX_FILES:
                            cut = True
                        else:
                            out.append(Path(e.path))
                except OSError:
                    continue
        level = nxt
        if not level:
            break
    return out, cut


def find_return(entity_key: str, entity, prior: str, settings_path) -> Found:
    """The one filed return for ``entity`` and year ``prior`` found in its Accounts folder, if any."""
    import configs  # noqa: PLC0415
    import filed_return  # noqa: PLC0415
    from agents.skill_ais_reconcile import reconcile_return as rr  # noqa: PLC0415

    folder, why = configs.entity_accounts_folder(
        entity_key, getattr(entity, "folder_name", ""), prior, settings_path)
    if folder is None:
        return Found("none", why=why)
    files, cut = _json_files(folder)
    passed: list[tuple[Path, object]] = []
    for p in files:
        try:
            if p.stat().st_size > MAX_BYTES:
                continue
            fr = filed_return.parse_filed_return(p, entity_key)
            if rr.check_return_guard(fr, getattr(entity, "pan", ""), prior) is None:
                passed.append((p, fr))
        except Exception:
            continue          # a broken or unrelated file is simply not a candidate
    if len(passed) == 1:
        return Found("one", fr=passed[0][1], path=passed[0][0], names=[passed[0][0].name])
    if len(passed) > 1:
        return Found("many", names=[p.name for p, _ in passed])
    return Found("none", why=(f"no return for {prior} was found in the Accounts folder"
                              + (" (too many files to look through)" if cut else "")))
