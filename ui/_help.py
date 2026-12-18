"""
ui/_help.py — in-app help rendering.

Single source of truth is each skill's `help:` block (parsed by
agents.registry into SkillInfo.help). This module turns that block into:

  * `maybe_info(cls, text)`  — Tier-1 tooltips: an {"info": ...} kwarg for any
    Gradio component that supports it (feature-detected, version-safe).
  * `render_inline(skill)`   — the collapsible "How to use" panel shown on each
    skill tab (Markdown body + an Outputs block with native title= hover).
  * `render_help_tab(skills)`— the central, browsable Help tab.
  * `GuidePage` / `load_guide` / `render_guide_panel` — a hand-written guide kept
    as a Markdown file under docs/guides/ (the Advance Tax screen has no skill
    manifest, so its guide is not a `help:` block).
  * `HELP_CSS`               — Tier-2 hover-tooltip styling (appended to APP_CSS).

Edit help text in the skill's skill.yaml `help:` block, not here.
"""
from __future__ import annotations

import html
import inspect
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

import gradio as gr

if TYPE_CHECKING:
    from agents.registry import SkillInfo


# ---------------------------------------------------------------------------
# Tier 1 — feature-detected `info=` helper text.
# ---------------------------------------------------------------------------

_INFO_SUPPORT: dict[type, bool] = {}


def _supports_info(cls: type) -> bool:
    if cls not in _INFO_SUPPORT:
        try:
            _INFO_SUPPORT[cls] = "info" in inspect.signature(cls.__init__).parameters
        except (ValueError, TypeError):
            _INFO_SUPPORT[cls] = False
    return _INFO_SUPPORT[cls]


def maybe_info(cls: type, text: str | None) -> dict:
    """Return {'info': text} if `cls` accepts an info= kwarg, else {}."""
    if text and _supports_info(cls):
        return {"info": text}
    return {}


def input_info_map(skill: "SkillInfo") -> dict[str, str]:
    """Map input name -> short helper text for the component's info= slot."""
    out: dict[str, str] = {}
    if not skill.help:
        return out
    for hi in skill.help.inputs:
        text = hi.tooltip or hi.accepts
        if text:
            out[hi.name] = text
    return out


def _esc(text: str) -> str:
    """Plain text in a panel body: a literal <year> must show as text, not be
    swallowed as an HTML tag (the drawn sample itself is the only raw HTML)."""
    return html.escape(text, quote=False)


def sample_panel_markdown(hi) -> str:
    """UI-21: HTML/Markdown body of the "What does this file look like?" panel
    for one help input, or "" when that input has no sample/description.

    Everything here is authored in the manifest and made up -- never a real
    document image."""
    if hi is None:
        return ""
    if not (hi.sample_html or hi.looks_like or hi.not_these or hi.filename_note):
        return ""
    parts: list[str] = []
    if hi.sample_html:
        parts.append(hi.sample_html)
    if hi.looks_like:
        parts.append("**What it looks like.** " + _esc(hi.looks_like))
    if hi.not_these:
        parts.append(
            "**Look-alikes NOT to pick here:**\n"
            + "\n".join(f"- {_esc(x)}" for x in hi.not_these)
        )
    if hi.filename_note:
        parts.append("**File names.** " + _esc(hi.filename_note))
    return "\n\n".join(parts)


def mount_sample_panel(skill: "SkillInfo", input_name: str) -> bool:
    """Mount a collapsed accordion with the sample under the current input.
    Returns True when a panel was drawn; an input with no sample draws
    nothing and renders as before."""
    if not skill.help:
        return False
    hi = next((h for h in skill.help.inputs if h.name == input_name), None)
    body = sample_panel_markdown(hi)
    if not body:
        return False
    import gradio as gr
    with gr.Accordion("What does this file look like?", open=False):
        gr.Markdown(body, sanitize_html=False)
    return True


def gathered_samples_markdown(skill: "SkillInfo", drop_input) -> str:
    """UI-25: ONE body gathering the samples of the inputs that `drop_input`
    lists in gather_samples, in that order, one short heading per kind. Each
    kind shows the same sample_html / looks_like / not_these its own picker
    shows; the file-name note is shown once, at the end. Built from the
    existing help entries (nothing is copied). An input with no sample is
    skipped, so no empty heading is drawn. "" when nothing is gathered."""
    names = getattr(drop_input, "gather_samples", ()) or ()
    if not names or not skill.help:
        return ""
    labels = _input_labels(skill)
    by_name = {h.name: h for h in skill.help.inputs}
    parts: list[str] = []
    notes: list[str] = []
    for name in names:
        hi = by_name.get(name)
        if hi is None or not (hi.sample_html or hi.looks_like or hi.not_these):
            continue
        parts.append("#### " + (hi.heading or labels.get(name, name)))
        if hi.sample_html:
            parts.append(hi.sample_html)
        if hi.looks_like:
            parts.append("**What it looks like.** " + _esc(hi.looks_like))
        if hi.not_these:
            parts.append("**Look-alikes NOT to pick here:**" + chr(10)
                         + chr(10).join(f"- {_esc(x)}" for x in hi.not_these))
        if hi.filename_note and hi.filename_note not in notes:
            notes.append(hi.filename_note)
    if not parts:
        return ""
    for n in notes:
        parts.append("**File names.** " + _esc(n))
    return (chr(10) * 2).join(parts)


def mount_gathered_panel(skill: "SkillInfo", drop_input) -> bool:
    """Mount the collapsed gathered-samples panel under `drop_input`. Returns
    False (drawing nothing) when the input lists no samples."""
    body = gathered_samples_markdown(skill, drop_input)
    if not body:
        return False
    title = getattr(drop_input, "gather_samples_title", "") or "What do these files look like?"
    with gr.Accordion(title, open=False):
        gr.Markdown(body, sanitize_html=False)
    return True


# ---------------------------------------------------------------------------
# Shared derivations.
# ---------------------------------------------------------------------------

def _output_pattern(skill: "SkillInfo") -> str:
    folder = (skill.help.output_folder if skill.help else "Data/outputs/").rstrip("/")
    if skill.output.type == "directory":
        return f"{folder}/YYYY-MM-DD-HHMMSS-{skill.output.suffix}/"
    return f"{folder}/YYYY-MM-DD-HHMMSS-<input>-{skill.output.suffix}{skill.output.extension}"


def _input_labels(skill: "SkillInfo") -> dict[str, str]:
    return {si.name: si.label for si in skill.inputs}


# ---------------------------------------------------------------------------
# Markdown body (overview, when-to-use, inputs, steps, tips, troubleshooting).
# ---------------------------------------------------------------------------

_CODE_RE = re.compile(
    r"(?P<fence>^[ ]{0,3}(?P<f>`{3,}|~{3,})[^\n]*\n.*?(?:^[ ]{0,3}(?P=f)[`~]*[ \t]*$|\Z))"
    r"|(?P<span>(?<![`\\])(?P<t>`+)(?!`)(?:(?!\n[ \t]*\n).)+?(?<!`)(?P=t)(?!`))",
    re.M | re.S,
)


def _escape_md(text: str) -> str:
    """DOC-16: manifest help text goes to a Markdown component that passes raw HTML
    through, so a placeholder such as <GnuCash profile root> was read as a hidden tag
    and the rest of the paragraph vanished. Escape `<` and `&` so they show as written.
    Inside a backtick span or a fenced block Markdown already shows them literally, so
    those parts are left alone (escaping there would print a visible `&lt;`)."""
    if not text or ("<" not in text and "&" not in text):
        return text

    def _plain(chunk: str) -> str:
        return chunk.replace("&", "&amp;").replace("<", "&lt;")

    out: list[str] = []
    pos = 0
    for m in _CODE_RE.finditer(text):
        out.append(_plain(text[pos:m.start()]))
        out.append(m.group(0))
        pos = m.end()
    out.append(_plain(text[pos:]))
    return "".join(out)


def _markdown_body(skill: "SkillInfo") -> str:
    h = skill.help
    labels = _input_labels(skill)
    badge = "Runs offline (no LLM)." if not skill.requires.llm else "Needs an LLM endpoint."
    deps = ""
    if skill.requires.native_binaries or skill.requires.external_tools:
        deps = " Requires: " + _escape_md(", ".join(
            list(skill.requires.native_binaries) + list(skill.requires.external_tools)
        )) + "."
    parts: list[str] = [f"_{badge}{deps}_"]
    if h.overview:
        parts.append(_escape_md(h.overview))
    if h.when_to_use:
        parts.append(f"**When to use it.** {_escape_md(h.when_to_use)}")
    if h.inputs:
        parts.append("**Inputs**")
        for hi in h.inputs:
            lbl = _escape_md(labels.get(hi.name, hi.name))
            acc = f" — accepts: {_escape_md(hi.accepts)}" if hi.accepts else ""
            parts.append(f"- **{lbl}**{acc}")
            if hi.gotchas:
                parts.append(f"    - ⚠️ {_escape_md(hi.gotchas)}")
    steps = h.steps or ("Provide the input(s) and click **Run**.",)
    parts.append("**How to run**")
    parts.append("\n".join(f"{i}. {_escape_md(s)}" for i, s in enumerate(steps, 1)))
    if h.tips:
        parts.append(f"**Tips.** {_escape_md(h.tips)}")
    if h.troubleshooting:
        parts.append("**Troubleshooting**")
        for t in h.troubleshooting:
            fix = f" → {_escape_md(t.fix)}" if t.fix else ""
            parts.append(f"- _{_escape_md(t.problem)}_{fix}")
    return "\n\n".join(parts)


# ---------------------------------------------------------------------------
# Outputs block — native title= hover for "interpreting outputs".
# ---------------------------------------------------------------------------

def _outputs_html(skill: "SkillInfo") -> str:
    h = skill.help
    folder = html.escape((h.output_folder if h else "Data/outputs/"))
    rows = []
    files = h.output_files if h else ()
    if not files:
        files_html = f'<li><code>{html.escape(_output_pattern(skill))}</code></li>'
    else:
        for f in files:
            tip = html.escape(f.tooltip)
            name = html.escape(f.name)
            trigger = (f'<abbr class="pa-tip" title="{tip}">&#9432;</abbr>'
                       if f.tooltip else "")
            desc = f' — {tip}' if f.tooltip else ""
            rows.append(f'<li><code>{name}</code> {trigger}{desc}</li>')
        files_html = "\n".join(rows)
    return (
        '<div class="pa-help-out">'
        f'<p><b>Output</b> → written to <code>{folder}</code>:</p>'
        f'<pre>{html.escape(_output_pattern(skill))}</pre>'
        f'<ul>{files_html}</ul>'
        '</div>'
    )


# ---------------------------------------------------------------------------
# Hand-written guides (Markdown files under docs/guides/).
# ---------------------------------------------------------------------------

PROJECT_ROOT = Path(__file__).resolve().parent.parent
ADVANCE_TAX_GUIDE = "Advance-Tax-Guide.md"


def guides_dir() -> Path:
    """Where the guide files are read from: the frozen app's bundle
    (_MEIPASS/docs/guides, shipped by bundling/paskills.spec) or, from source,
    the repo's docs/guides. One source file serves both."""
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        return Path(meipass) / "docs" / "guides"
    return PROJECT_ROOT / "docs" / "guides"


def load_guide(filename: str) -> str:
    """The guide's Markdown. A file that is missing or cannot be read gives one
    visible line naming it, never a blank panel."""
    path = guides_dir() / filename
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, ValueError):
        return f"**The guide file `{filename}` was not found.** Looked in `{guides_dir()}`."


@dataclass(frozen=True)
class GuidePage:
    """A Help-tab page that is a Markdown guide file rather than a skill's help block.
    `name` is the unique dropdown value, `label` the tab path shown."""
    name: str
    label: str
    filename: str

    def markdown(self) -> str:
        return load_guide(self.filename)


def render_guide_panel(filename: str) -> None:
    """The collapsed "How to use" panel holding a guide file. Call inside an open gr context."""
    with gr.Accordion("How to use", open=False):
        gr.Markdown(load_guide(filename))


# ---------------------------------------------------------------------------
# Public: inline panel (per skill tab).
# ---------------------------------------------------------------------------

def render_inline(skill: "SkillInfo") -> None:
    """Render the collapsible help panel. Call inside an open gr context."""
    if not skill.help or skill.help.is_empty():
        return
    with gr.Accordion("ℹ️  How to use — formats & output", open=False):
        gr.Markdown(_markdown_body(skill))
        gr.HTML(_outputs_html(skill))


# ---------------------------------------------------------------------------
# Public: central Help tab.
# ---------------------------------------------------------------------------

# Shown at the bottom of the Help tab — how to edit the help content itself.
EDIT_HELP_MD = (
    "All of this help — overviews, input formats, steps, output explanations, "
    "tips and troubleshooting — is generated from a single **`help:`** block in "
    "each skill's manifest. There is nothing to edit in the app itself.\n\n"
    "**To change a skill's help:**\n\n"
    "1. Open `src/agents/skill_<name>/skill.yaml`.\n"
    "2. Edit its `help:` block (fields: `overview`, `when_to_use`, `inputs` "
    "[`tooltip` / `accepts` / `gotchas`], `steps`, `outputs` [`folder`, `files` "
    "with `name` + `tooltip`], `tips`, `troubleshooting` [`problem` / `fix`]).\n"
    "3. Regenerate the guides:\n\n"
    "   ```\n   python scripts/gen_docs.py\n   ```\n\n"
    "This **Help** tab and the inline panel on each skill tab read the `help:` "
    "block live, so they refresh the next time the app starts — no regeneration "
    "needed for them. Running `gen_docs.py` refreshes the Markdown guides in "
    "`docs/user-guide/`, the bundled `docs/USER-GUIDE.html`, and "
    "`docs/dev/skills-reference.md`.\n\n"
    "Full details: `docs/dev/help-block-schema.md` and "
    "`docs/dev/editing-help.md`. The CI check `tests/test_help_coverage.py` "
    "fails if a skill ships without help, if help and manifest inputs disagree, "
    "if help names a tab, field or status the app does not have, if the offline "
    "or LLM wording drifts, or if the generated docs are stale."
)


def help_entries(entries: list[tuple[str, "SkillInfo"]]) -> list[tuple[str, "SkillInfo"]]:
    """UI-56: keep only the (label, page) entries whose skill has help; a GuidePage is
    always kept. Pure."""
    return [(label, s) for label, s in entries
            if isinstance(s, GuidePage) or (s.help and not s.help.is_empty())]


def help_page(entries: list[tuple[str, "SkillInfo"]], value: str) -> tuple[str, str]:
    """UI-56: the (markdown, outputs html) for the dropdown value (a skill.name). Two skills
    can share a display name, so the value is the unique skill name; an unknown value falls
    back to the first page. Pure."""
    helped = help_entries(entries)
    by_value = {s.name: s for _, s in helped}
    s = by_value.get(value, helped[0][1])
    if isinstance(s, GuidePage):
        return s.markdown(), ""
    return _markdown_body(s), _outputs_html(s)


def render_help_tab(entries: list[tuple[str, "SkillInfo"]]) -> None:
    """Render the central Help tab: pick a page (the tab path, in app order), read its guide.
    `entries` is [(label, skill)] from webui.help_page_order."""
    helped = help_entries(entries)
    gr.Markdown(
        "## Help\n\nEvery skill writes to the **`Data/outputs/`** folder with a "
        "timestamped filename. Pick a skill below for its inputs, formats, steps "
        "and how to read each output. Hover the ⓘ icons for output details."
    )
    if not helped:
        gr.Markdown("_No skill help authored yet._")
        return

    choices = [(label, s.name) for label, s in helped]
    picker = gr.Dropdown(label="Skill", choices=choices, value=choices[0][1],
                         interactive=True)
    first = help_page(helped, choices[0][1])
    body = gr.Markdown(first[0])
    outs = gr.HTML(first[1])

    def _show(value: str):
        return help_page(helped, value)

    picker.change(_show, inputs=picker, outputs=[body, outs])

    # How to change the help content itself (for maintainers).
    with gr.Accordion("\U0001f6e0  How to change this help", open=False):
        gr.Markdown(EDIT_HELP_MD)


# ---------------------------------------------------------------------------
# Tier 2 — hover tooltip CSS (appended to APP_CSS in webui.py).
# ---------------------------------------------------------------------------

HELP_CSS = """
.pa-help-out ul { margin: 4px 0 0 0; padding-left: 20px; }
.pa-help-out li { margin: 4px 0; }
.pa-help-out pre {
    background: #262626; color: #F5F5F5; padding: 8px 10px; border-radius: 6px;
    overflow: auto; font-family: "JetBrains Mono", ui-monospace, monospace;
    font-size: 0.86em;
}
.pa-tip { cursor: help; color: #60A5FA; text-decoration: none; margin: 0 3px; }
.pa-skill h3 { margin-top: 18px; border-bottom: 1px solid #262626; padding-bottom: 4px; }
"""
