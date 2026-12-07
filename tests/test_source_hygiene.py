"""R-17: tracked files hold no invisible characters and no byte-order mark.

An invisible character looks like its neighbour in an editor and in a diff, so
a change to one cannot be reviewed. Write such a character as an escape
(\\u00a0, \\ufeff) instead.

The scan covers every tracked text file. It skips Git LFS pointers, binary
files and files that are not valid UTF-8, and it leaves out the third-party
trees listed in EXCLUDED, which are kept exactly as shipped upstream.
"""
import re
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]

# Exact path prefixes that are not scanned. Each is a third-party tree.
EXCLUDED = {
    "bundling/launcher-gen/": "third-party tree, kept exactly as shipped upstream",
    "bundling/installer/": "third-party tree, kept exactly as shipped upstream",
    "vendor/": "third-party tree, kept exactly as shipped upstream",
}

# More than this many files must be scanned, so the test can never pass over nothing.
MIN_FILES_SCANNED = 500

# Format (Cf), line and paragraph separators (Zl, Zp), control characters other
# than tab, LF and CR, spaces other than the ASCII space, and four blank-looking
# Hangul fillers. Built once from the code point ranges.
def _build_pattern() -> "re.Pattern[str]":
    import sys
    import unicodedata

    chars = []
    for cp in range(sys.maxunicode + 1):
        if 0xD800 <= cp <= 0xDFFF:
            continue
        ch = chr(cp)
        cat = unicodedata.category(ch)
        if (
            cat in ("Cf", "Zl", "Zp")
            or (cat == "Cc" and ch not in "\t\n\r")
            or (cat == "Zs" and ch != " ")
            or cp in (0x115F, 0x1160, 0x3164, 0xFFA0)
        ):
            chars.append(re.escape(ch))
    return re.compile("[" + "".join(chars) + "]")


_PATTERN = _build_pattern()


def is_excluded(path: str) -> bool:
    return path.startswith(tuple(EXCLUDED))


def find_hits(text: str):
    """Return (line, col, code point) for each flagged character, 1-based."""
    hits = []
    if text.startswith("\ufeff"):
        hits.append((1, 1, 0xFEFF))
    start = 1 if text.startswith("\ufeff") else 0
    for m in _PATTERN.finditer(text, start):
        line = text.count("\n", 0, m.start()) + 1
        col = m.start() - (text.rfind("\n", 0, m.start()) + 1) + 1
        hits.append((line, col, ord(m.group())))
    return hits


def _tracked_files():
    cp = subprocess.run(["git", "ls-files", "-z"], cwd=REPO, capture_output=True)
    assert cp.returncode == 0, "git ls-files failed: " + cp.stderr.decode("utf-8", "replace")
    return [p.decode("utf-8") for p in cp.stdout.split(b"\0") if p]


def test_tracked_files_hold_no_invisible_characters():
    scanned = 0
    problems = []
    for rel in _tracked_files():
        if is_excluded(rel):
            continue
        data = (REPO / rel).read_bytes()
        if data.startswith(b"version https://git-lfs") or b"\0" in data:
            continue
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            continue
        scanned += 1
        for line, col, cp in find_hits(text):
            problems.append("%s:%d:%d U+%04X" % (rel, line, col, cp))
    assert scanned > MIN_FILES_SCANNED, "only %d files scanned" % scanned
    assert not problems, "invisible characters (write them as escapes):\n" + "\n".join(problems)


# ---- the checker itself (A1) ------------------------------------------------

@pytest.mark.parametrize("text, cp", [
    ("\ufeffabc", 0xFEFF),
    ("ab\ufeffc", 0xFEFF),
    ("a\u00a0b", 0x00A0),
    ("a\u200bb", 0x200B),
    ("a\u202eb", 0x202E),
    ("a\u0007b", 0x0007),
    ("a\u3164b", 0x3164),
])
def test_checker_flags_invisible_characters(text, cp):
    assert [h[2] for h in find_hits(text)] == [cp]


def test_checker_reports_line_and_column():
    assert find_hits("ab\ncd\u00a0e") == [(2, 3, 0xA0)]
    assert find_hits("\ufeffabc") == [(1, 1, 0xFEFF)]


@pytest.mark.parametrize("text", [
    "plain ascii text",
    "a\tb\tc",
    "line one\r\nline two\r\n",
    "an escape written as text: \\u00a0 and \\ufeff",
    "accents and symbols are fine: café ₹ —",
])
def test_checker_passes_ordinary_text(text):
    assert find_hits(text) == []


def test_excluded_prefixes_are_skipped_and_lookalikes_are_scanned():
    assert is_excluded("bundling/launcher-gen/a.py")
    assert is_excluded("bundling/installer/x/y.txt")
    assert is_excluded("vendor/pkg/a.py")
    assert not is_excluded("bundling/launcher-gen-x/a.py")
    assert not is_excluded("src/vendor/a.py")
    assert not is_excluded("bundling/other/a.py")
    assert all(reason for reason in EXCLUDED.values())
