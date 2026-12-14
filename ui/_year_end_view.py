"""YE-04: what the Year-End Close screen shows, and how Part 1 and Part 2 run.

Pure: no Gradio, no file access of its own. The screen (ui/tabs/year_end.py)
draws what ``describe`` returns; ``run_part1`` / ``run_part2`` call the existing
step functions of agents.skill_year_end_close through ``run_step`` (the agent's
``run``), so every guard in those steps (the book-write guard, YE-05's copy
rules, step 2 needing step 1, step 4 needing step 2, step 5 needing step 4)
stays exactly where it was. This module only orders the calls and stops the
chain when a step stops.

State read here is the state the agent already saves per entity and year
(``{"steps": {"1": {"passed", "at"}, ...}, "done"}``): nothing new is saved.
"""
from __future__ import annotations

import html
from dataclasses import dataclass, field
from datetime import datetime

STEP_1 = "1 - Copy the final book to the Drive year folder"
STEP_2 = "2 - Carry the book into the next year"
STEP_4 = "4 - Check the new book is closed"
STEP_5 = "5 - List what can be cleaned up"

BLUE, AMBER, GREEN = "blue", "amber", "green"


def fy_label(fy: str) -> str:
    """"2025-26" -> "2025-26 (into 2026-27)"; anything else is shown as given."""
    try:
        y = int(str(fy)[:4])
        if str(fy)[4] != "-" or (y + 1) % 100 != int(str(fy)[5:7]):
            raise ValueError
    except (ValueError, IndexError):
        return str(fy)
    return f"{fy} (into {y + 1}-{(y + 2) % 100:02d})"


def check_year(year) -> str | None:
    """An error line when the year is not a real YYYY-YY (including "Other (type a year)")."""
    y = str(year or "").strip()
    try:
        if len(y) != 7 or y[4] != "-" or (int(y[:4]) + 1) % 100 != int(y[5:]):
            raise ValueError
    except ValueError:
        return "Pick a closing year, or type one as YYYY-YY (e.g. 2027-28) in the box that appeared."
    return None


def next_fy(fy: str) -> str:
    try:
        y = int(str(fy)[:4]) + 1
        return f"{y}-{(y + 1) % 100:02d}"
    except ValueError:
        return "the next year"


def _rec(state: dict, n: int) -> dict:
    r = ((state or {}).get("steps") or {}).get(str(n))
    return r if isinstance(r, dict) else {}


def _passed(state: dict, n: int) -> bool:
    return bool(_rec(state, n).get("passed"))


def part1_passed(state: dict) -> bool:
    """Part 1 is passed when step 1 and step 2 both passed."""
    return _passed(state, 1) and _passed(state, 2)


def when(state: dict, n: int) -> str:
    """"12 Dec 14:23" from a saved step time; "" when there is none."""
    try:
        t = datetime.fromisoformat(str(_rec(state, n).get("at")))
    except (TypeError, ValueError):
        return ""
    return f"{t.day} {t.strftime('%b %H:%M')}"


def stage(state: dict) -> int:
    """0 nothing done, 1 Part 1 done, 2 the check failed, 3 all done."""
    if part1_passed(state):
        if _rec(state, 4):
            if _passed(state, 4) and state.get("done"):
                return 3
            if not _passed(state, 4):
                return 2
        return 1
    return 0


@dataclass
class View:
    stage: int
    tone: str
    status: str
    p1_badge: str
    p1_button: str
    p1_primary: bool
    p1_ticks: tuple
    p1_when: str
    you_badge: str
    p2_badge: str
    p2_button: str
    p2_enabled: bool
    p2_primary: bool
    p2_ticks: tuple
    p2_when: str
    fy: str = ""
    next_fy: str = ""


def describe(state: dict, fy: str) -> View:
    """The whole screen state from the saved run state of one entity and year."""
    s = stage(state)
    nxt = next_fy(fy)
    t1 = when(state, 2)
    t4 = when(state, 4)
    if s == 0:
        part = (_passed(state, 1) and not _passed(state, 2))
        status = (f"Part 1 stopped part-way for {fy}. Run Part 1 again." if part
                  else f"Nothing run yet for {fy}. Start with Part 1.")
        tone = BLUE
    elif s == 1:
        status = (f"Part 1 done {t1}. " if t1 else "Part 1 done. ") + \
            "Next: close the books in GnuCash, then Run Part 2."
        tone = BLUE
    elif s == 2:
        status = (f"Part 2 stopped {t4}: the {nxt} book is not closed for {fy} yet. "
                  "Close it in GnuCash, then Run Part 2 again.")
        tone = AMBER
    else:
        status = f"All done {t4}. Run the clean-up script when you are ready."
        tone = GREEN
    done1 = part1_passed(state)
    you = {0: "WAITING", 1: "NEXT - YOU", 2: "NOT YET", 3: "DONE (CHECKED)"}[s]
    p2b = {0: "WAITING", 1: "THEN", 2: "CHECK FAILED", 3: "DONE"}[s]
    return View(
        stage=s, tone=tone, status=status,
        p1_badge="NEXT" if s == 0 else "DONE",
        p1_button="Run Part 1" if s == 0 and not done1 else "Re-run",
        p1_primary=(s == 0),
        p1_ticks=(_passed(state, 1), _passed(state, 2)),
        p1_when=f"Last run {t1}, passed" if done1 and t1 else "",
        you_badge=you,
        p2_badge=p2b,
        p2_button={0: "Run Part 2", 1: "Run Part 2", 2: "Run Part 2 again", 3: "Re-run"}[s],
        p2_enabled=done1,
        p2_primary=(s in (1, 2)),
        p2_ticks=(s == 3, s == 3),
        p2_when=({2: f"Last run {t4}, stopped at the check",
                  3: f"Last run {t4}, passed"}.get(s, "")),
        fy=fy, next_fy=nxt)


_BADGE = {"DONE": ("#14532d", "#bbf7d0"), "DONE (CHECKED)": ("#14532d", "#bbf7d0"),
          "NEXT": ("#1e3a8a", "#bfdbfe"), "NEXT - YOU": ("#1e3a8a", "#bfdbfe"),
          "WAITING": ("#27272a", "#a1a1aa"), "THEN": ("#27272a", "#d4d4d8"),
          "NOT YET": ("#78350f", "#fde68a"), "CHECK FAILED": ("#78350f", "#fde68a")}
_TONE = {BLUE: ("#0f172a", "#1e3a8a"), AMBER: ("#2a1a08", "#b45309"), GREEN: ("#0c1f14", "#15803d")}


def _badge(text: str) -> str:
    bg, fg = _BADGE.get(text, ("#27272a", "#d4d4d8"))
    return (f'<span style="font-size:12px;font-weight:700;padding:2px 8px;border-radius:999px;'
            f'background:{bg};color:{fg}">{html.escape(text)}</span>')


def _tick(done: bool, failed: bool = False) -> str:
    return "Failed:" if failed else ("Done:" if done else "-")


def status_html(v: View) -> str:
    bg, line = _TONE[v.tone]
    return (f'<div class="ye-status" data-tone="{v.tone}" style="background:{bg};border:1px solid {line};'
            f'border-radius:8px;padding:10px 14px"><strong>Where you are:</strong> '
            f'{html.escape(v.status)}</div>')


def part1_html(v: View) -> str:
    a, b = v.p1_ticks
    return (f'<div class="ye-card">{_badge(v.p1_badge)} <strong>Part 1 - Prepare the next year</strong>'
            f'<div>{_tick(a)} Copy the final {html.escape(v.fy)} book to the Drive year folder<br>'
            f'{_tick(b)} Carry the book into {html.escape(v.next_fy)}: folder, book, learned-rules files, '
            f'registry entry, Drive shortcut</div>'
            f'<div style="font-size:12px;opacity:.75">{html.escape(v.p1_when)}</div></div>')


def you_html(v: View) -> str:
    return (f'<div class="ye-you" style="border:1px dashed #3f3f46;border-radius:10px;padding:10px 14px">'
            f'{_badge(v.you_badge)} <strong>You - Close the {html.escape(v.fy)} books in GnuCash</strong>'
            f'<div>Open the new {html.escape(v.next_fy)} book in GnuCash and close the books as at '
            f'31 March. No button here: Part 2 checks it.</div></div>')


def part2_html(v: View) -> str:
    failed = v.stage == 2
    return (f'<div class="ye-card">{_badge(v.p2_badge)} <strong>Part 2 - Check and clean up</strong>'
            f'<div>{_tick(v.p2_ticks[0], failed)} Check the {html.escape(v.next_fy)} book is closed for '
            f'{html.escape(v.fy)}<br>{_tick(v.p2_ticks[1])} List what can be cleaned up '
            f'(Recycle Bin script, you run it)</div>'
            f'<div style="font-size:12px;opacity:.75">{html.escape(v.p2_when)}</div></div>')


# ---------------------------------------------------------------- running

@dataclass
class PartResult:
    ok: bool
    heading: str
    body: str
    cleanup_script: str | None = None
    ran: list = field(default_factory=list)


def _failed(reply: str) -> bool:
    """A step reply that says it stopped or failed (the agent's own wording)."""
    r = str(reply).lstrip()
    return r.startswith("Stopped") or r.startswith("FAIL")


def _script_of(reply) -> str | None:
    for e in getattr(reply, "extra_outputs", ()) or ():
        if e.get("key") == "cleanup_script" and e.get("path"):
            return str(e["path"])
    return None


def run_part1(run_step, fy: str) -> PartResult:
    """Step 1, then step 2. Step 2 is not called when step 1 stops."""
    ran, parts = [], []
    r1 = str(run_step(STEP_1))
    ran.append(1)
    parts.append(r1)
    if _failed(r1):
        return PartResult(False, "Part 1 - Prepare the next year: stopped", "\n\n".join(parts), None, ran)
    r2 = str(run_step(STEP_2))
    ran.append(2)
    parts.append(r2)
    if _failed(r2):
        return PartResult(False, "Part 1 - Prepare the next year: stopped", "\n\n".join(parts), None, ran)
    return PartResult(True, "Part 1 - Prepare the next year: done", "\n\n".join(parts), None, ran)


def run_part2(run_step, load_state, fy: str) -> PartResult:
    """Step 4 (the check), then step 5 (the clean-up list). Nothing runs unless Part 1
    has passed for this entity and year; step 5 is not called when the check fails."""
    if not part1_passed(load_state()):
        return PartResult(False, "Part 2 - Check and clean up: not started",
                          f"Run Part 1 for {fy} first. Part 2 waits until it has passed.", None, [])
    ran, parts = [], []
    r4 = run_step(STEP_4)
    ran.append(4)
    parts.append(str(r4))
    if _failed(str(r4)):
        return PartResult(False, "Part 2 - Check and clean up: stopped at the check",
                          "\n\n".join(parts) + "\n\nThe clean-up list was not made: it waits for the check.",
                          None, ran)
    r5 = run_step(STEP_5)
    ran.append(5)
    parts.append(str(r5))
    if _failed(str(r5)):
        return PartResult(False, "Part 2 - Check and clean up: stopped", "\n\n".join(parts), None, ran)
    return PartResult(True, "Part 2 - Check and clean up: done", "\n\n".join(parts), _script_of(r5), ran)
