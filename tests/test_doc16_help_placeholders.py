"""DOC-16: in-app help text must show placeholders written in angle brackets.

The manifest help text goes to a Markdown component that passes raw HTML through, so
`<GnuCash profile root>` was read as a hidden tag and the rest of the paragraph was
lost. `_markdown_body` now escapes `<` and `&` outside code spans and fenced blocks.

"Visible text" below is what a browser shows for the body: the body is rendered with
markdown-it (raw HTML on, as in the app) and the tags are dropped, so an unknown tag
such as <format> swallows its own text exactly as it did on screen.

Tests marked NEGATIVE assert that the wrong behaviour does not happen. Synthetic text only.
"""
from __future__ import annotations

import dataclasses
import re
from html.parser import HTMLParser

import gradio as gr
import pytest
from markdown_it import MarkdownIt

from ui import _help, webui

PLACEHOLDER = re.compile(r"<[^<>\s][^<>]*>")


class _Text(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_data(self, data):
        self.parts.append(data)


def visible(body: str) -> str:
    """The text a reader sees for a Markdown body that lets raw HTML through."""
    p = _Text()
    p.feed(MarkdownIt("commonmark", {"html": True}).render(body))
    p.close()
    return "".join(p.parts)


def _outside_code(text: str) -> str:
    return _help._CODE_RE.sub("", text)


def _help_strings(skill) -> list[str]:
    h = skill.help
    out = [h.overview, h.when_to_use, h.tips, *h.steps]
    for hi in h.inputs:
        out += [hi.accepts, hi.gotchas]
    for t in h.troubleshooting:
        out += [t.problem, t.fix]
    out += [i.label for i in skill.inputs]
    return [s for s in out if s]


@pytest.fixture(scope="module")
def helped():
    return [s for s in webui._discover_skills() if s.help and not s.help.is_empty()]


def _with(skill, **help_changes):
    return dataclasses.replace(skill, help=dataclasses.replace(skill.help, **help_changes))


# --- every screen: each placeholder is visible --------------------------------------

def test_every_placeholder_in_every_skills_help_is_visible_text(helped):
    assert helped, "no skill with help was found"
    seen = 0
    for s in helped:
        shown = visible(_help._markdown_body(s))
        for text in _help_strings(s):
            for ph in PLACEHOLDER.findall(_outside_code(text)):
                seen += 1
                assert ph in shown, f"{s.name}: {ph!r} is not visible"
    assert seen >= 10      # the real manifests carry placeholders today; zero would mean the check is blind


def test_the_three_reported_screens_keep_their_full_sentences(helped):
    by = {s.name: s for s in helped}
    ye = visible(_help._markdown_body(by["year_end_close"]))
    assert "<GnuCash profile root>" in ye and "<Drive Accounts root>" in ye
    assert "closing 2025-26 reads" in ye
    pg = visible(_help._markdown_body(by["Parser Generator"]))
    assert "<X>" in pg and "<format>" in pg and "parse_<format>.py path" in pg
    pc = visible(_help._markdown_body(by["partner_comp_recon"]))
    for ph in ("<source>", "<FIRM>", "<FY>", "<date>", "<year>"):
        assert ph in pc


def test_what_follows_a_placeholder_is_not_lost(helped):    # NEGATIVE: the paragraph is not cut at "<"
    s = _with(helped[0], overview="Open <GnuCash profile root> then press Check. The end.")
    shown = visible(_help._markdown_body(s))
    assert "Open <GnuCash profile root> then press Check. The end." in shown


# --- the guard: a future placeholder cannot bring the fault back ---------------------

def test_no_unescaped_tag_outside_code_reaches_any_body(helped):    # NEGATIVE
    for s in helped:
        body = _outside_code(_help._markdown_body(s))
        assert not re.search(r"<[A-Za-z/!?]", body), s.name


def test_a_placeholder_added_to_any_field_still_shows(helped):
    """Add one to every field the body shows, on every skill: all are visible."""
    for s in helped:
        h = s.help
        fields = {"overview": "A <ovw> b", "when_to_use": "A <when> b", "tips": "A <tips> b",
                  "steps": ("A <step> b",),
                  "inputs": tuple(dataclasses.replace(i, accepts="A <acc> b", gotchas="A <got> b")
                                  for i in h.inputs),
                  "troubleshooting": (dataclasses.replace(h.troubleshooting[0], problem="A <prb> b",
                                                          fix="A <fix> b"),) if h.troubleshooting else ()}
        shown = visible(_help._markdown_body(_with(s, **fields)))
        want = ["<ovw>", "<when>", "<tips>", "<step>"]
        if h.inputs:
            want += ["<acc>", "<got>"]
        if h.troubleshooting:
            want += ["<prb>", "<fix>"]
        for w in want:
            assert w in shown, f"{s.name}: {w}"


def test_an_input_label_with_a_bracket_is_shown(helped):
    s = next(x for x in helped if x.help.inputs)
    name = s.help.inputs[0].name
    inputs = tuple(dataclasses.replace(i, label="Pick <one> & go") if i.name == name else i for i in s.inputs)
    assert "Pick <one> & go" in visible(_help._markdown_body(dataclasses.replace(s, inputs=inputs)))


# --- code stays code: no visible &lt; / &amp; ----------------------------------------

def test_a_code_span_is_left_alone():    # NEGATIVE: no &lt; or &amp; inside backticks
    got = _help._escape_md("Type `a <b> & c` and <d> & e")
    assert got == "Type `a <b> & c` and &lt;d> &amp; e"
    assert visible(got).strip() == "Type a <b> & c and <d> & e"


def test_a_double_backtick_span_and_a_fenced_block_are_left_alone():    # NEGATIVE
    got = _help._escape_md("x ``a ` <b>`` y <c>\n\n```\nrun <this> & that\n```\n\nz <d>")
    assert "``a ` <b>``" in got
    assert "```\nrun <this> & that\n```" in got
    assert "y &lt;c>" in got and "z &lt;d>" in got
    for bad in ("`a ` &lt;b>`", "run &lt;this>", "&amp; that"):
        assert bad not in got


def test_an_unclosed_backtick_does_not_hide_a_placeholder_after_it():    # NEGATIVE
    assert _help._escape_md("it's a ` quote then <x>") == "it's a ` quote then &lt;x>"


def test_a_backtick_span_never_runs_across_a_blank_line():    # NEGATIVE
    got = _help._escape_md("start ` one\n\nfoo <x> bar ` end")
    assert "&lt;x>" in got


def test_no_body_has_an_entity_inside_a_code_span_or_a_double_escape(helped):    # NEGATIVE
    for s in helped:
        body = _help._markdown_body(s)
        assert "&amp;lt;" not in body and "&amp;amp;" not in body, s.name
        for m in _help._CODE_RE.finditer(body):
            assert "&lt;" not in m.group(0) and "&amp;" not in m.group(0), s.name


def test_escaping_happens_once_whether_inline_or_on_the_help_tab(helped):    # NEGATIVE: not escaped twice
    entries = [(s.display_name, s) for s in helped]
    for s in helped:
        md, _ = _help.help_page(entries, s.name)
        assert md == _help._markdown_body(s)
        assert "&amp;lt;" not in md


# --- Markdown in the help text still works ---------------------------------------------

def test_markdown_in_help_text_still_renders():
    s_body = _help._escape_md("**bold** and _italic_ and [a link](https://example.invalid/x?a=1&b=2) and <p>")
    html = MarkdownIt("commonmark", {"html": True}).render(s_body)
    assert "<strong>bold</strong>" in html and "<em>italic</em>" in html
    assert '<a href="https://example.invalid/x?a=1&amp;b=2">a link</a>' in html
    assert "&lt;p&gt;" in html          # NEGATIVE: <p> is text, not a tag


def test_p_and_l_and_the_two_way_arrow_read_the_same(helped, monkeypatch):
    itr = next(s for s in helped if s.display_name == "ITR Workbook")
    new = visible(_help._markdown_body(itr))
    monkeypatch.setattr(_help, "_escape_md", lambda t: t)    # the old behaviour
    old = visible(_help._markdown_body(itr))
    assert "P&L" in new and "<->" in new
    assert new == old


def test_a_skill_with_no_special_characters_has_a_byte_identical_body(helped, monkeypatch):
    plain = [s for s in helped if not any(("<" in t or "&" in t) for t in _help_strings(s))]
    assert plain
    new = {s.name: _help._markdown_body(s) for s in plain}
    monkeypatch.setattr(_help, "_escape_md", lambda t: t)
    assert new == {s.name: _help._markdown_body(s) for s in plain}


def test_only_skills_with_a_bracket_or_ampersand_change(helped, monkeypatch):    # NEGATIVE
    new = {s.name: _help._markdown_body(s) for s in helped}
    monkeypatch.setattr(_help, "_escape_md", lambda t: t)
    for s in helped:
        special = any(("<" in t or "&" in t) for t in _help_strings(s))
        assert (new[s.name] != _help._markdown_body(s)) == special, s.name


def test_nothing_in_the_shipped_help_relies_on_raw_html(helped):
    """No manifest help text uses a real tag or an entity on purpose (checked 17 Dec)."""
    tag = re.compile(r"</?(?:a|b|i|u|p|br|hr|em|strong|kbd|code|pre|span|div|img|table|tr|td|ul|ol|li|sub|sup|details|summary|h[1-6])\b[^>]*>", re.I)
    ent = re.compile(r"&(?:[A-Za-z]+|#\d+|#x[0-9A-Fa-f]+);")
    for s in helped:
        for t in _help_strings(s):
            t = _outside_code(t)
            assert not tag.search(t), (s.name, t[:80])
            assert not ent.search(t), (s.name, t[:80])


# --- tooltips: info= already shows text as written, so it is NOT escaped ---------------

def test_a_tooltip_is_passed_to_info_unchanged(helped):    # NEGATIVE: never &lt; / &amp;
    """Measured in a real browser with Gradio 6.33, seen again with 6.34: info= escapes `<` and `&`
    itself and still renders **bold** and `code`; `<format>` shows as typed. Escaping here
    would print a visible `&lt;`."""
    assert _help.maybe_info(gr.Textbox, "a parse_<format>.py & b")["info"] == "a parse_<format>.py & b"
    for s in helped:
        for text in _help.input_info_map(s).values():
            assert "&lt;" not in text and "&amp;" not in text, s.name
    s = next(x for x in helped if x.name == "Parser Generator")
    s = _with(s, inputs=(dataclasses.replace(s.help.inputs[1], tooltip="", accepts="A new parse_<format>.py"),))
    assert _help.input_info_map(s)[s.help.inputs[0].name] == "A new parse_<format>.py"


# --- the description line above the help panel (banner) -----------------------------------

def _banner(skill) -> str:
    """The banner Markdown the real screen code draws for `skill` (generic screen, or the
    Year-End Close screen for that skill)."""
    from ui.tabs import _generic, year_end
    with gr.Blocks() as demo:
        if skill.name == "year_end_close":
            year_end.render(skill)
        else:
            _generic.render(skill)
    md = [b.value for b in demo.blocks.values()
          if isinstance(b, gr.Markdown) and isinstance(b.value, str) and b.value.startswith("## ")]
    assert md, "no banner was drawn"
    return md[0]


def _all_skills():
    return [s for s in webui._discover_skills() if s.name not in _help_skip_screens()]


def _help_skip_screens():
    from ui.tabs import _generic
    # screens that draw their own page and have no description banner of this shape
    return {n for n in _generic._CUSTOM_SCREENS if n != "year_end_close"}


def test_parser_generators_banner_shows_its_placeholders_and_last_sentence():
    s = next(x for x in webui._discover_skills() if x.name == "Parser Generator")
    shown = visible(_banner(s))
    assert "<X>" in shown and "<format>" in shown
    last = s.description.strip().split(". ")[-1].rstrip(".")
    assert last in shown


def test_a_placeholder_in_any_skills_description_is_visible_on_its_screen():
    skills = _all_skills()
    assert skills
    for s in skills:
        s2 = dataclasses.replace(s, description="Start <GnuCash root> & go. The end.")
        shown = visible(_banner(s2))
        assert "Start <GnuCash root> & go. The end." in shown, s.name


def test_the_network_badge_is_still_a_real_tag_not_visible_text():    # NEGATIVE
    s = next(x for x in webui._discover_skills() if x.name == "Parser Generator")
    s = dataclasses.replace(s, description="Open <X> now.",
                            requires=dataclasses.replace(s.requires, network=True))
    banner = _banner(s)
    assert "<span style=" in banner and "Network access</span>" in banner
    shown = visible(banner)
    assert "Network access" in shown and "<span" not in shown and "background:" not in shown
    assert "Open <X> now." in shown


def test_the_banner_is_escaped_once_only():    # NEGATIVE
    s = next(x for x in webui._discover_skills() if x.name == "Parser Generator")
    banner = _banner(dataclasses.replace(s, description="a <b> & c"))
    assert "a &lt;b> &amp; c" in banner
    assert "&amp;lt;" not in banner and "&amp;amp;" not in banner


def test_a_description_with_no_bracket_or_ampersand_gives_a_byte_identical_banner(monkeypatch):
    plain = [s for s in _all_skills() if "<" not in s.description and "&" not in s.description]
    assert plain
    new = {s.name: _banner(s) for s in plain}
    monkeypatch.setattr(_help, "_escape_md", lambda t: t)
    assert new == {s.name: _banner(s) for s in plain}
