"""AUD-15: the locked packages are checked against the public advisory list.

scripts/lock_advisory_check.py is what CI runs. The logic tests use a stand-in
for pip-audit (no network). The two end-to-end tests run the real pip-audit on
a synthetic lock; they skip only when pip-audit is not installed or the network
is down, and in CI (PASK_REQUIRE_PIP_AUDIT=1) a skip is a failure.
"""
from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "lock_advisory_check.py"
import lock_advisory_check as lac  # noqa: E402

HASH = "--hash=sha256:" + "0" * 64


def _lock(tmp_path: Path, pins: list[str]) -> Path:
    p = tmp_path / "lock.txt"
    body = "".join(f"{x} \\\n    {HASH}\n" for x in pins)
    with open(p, "w", encoding="utf-8", newline="\n") as f:      # LF, like the real lock
        f.write(body)
    return p


def _fake_audit(tmp_path: Path, report: dict, code: int = 0) -> str:
    """A stand-in 'pip-audit' that prints `report` and records its arguments."""
    stub = tmp_path / "fake_audit.py"
    stub.write_text(
        "import json, sys\n"
        f"open({str(tmp_path / 'args.txt')!r}, 'w').write(' '.join(sys.argv[1:]))\n"
        f"print(json.dumps({report!r}))\n"
        f"sys.exit({code})\n", encoding="utf-8")
    return f"{shlex.quote(sys.executable)} {shlex.quote(str(stub))}"


def _run(tmp_path, lock, audit_cmd, floor=2, ignore=None):
    ign = tmp_path / "ignore.txt"
    ign.write_text(ignore or "# none\n", encoding="utf-8")
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--lock", str(lock), "--ignore-file", str(ign),
         "--floor", str(floor), "--pip-audit", audit_cmd],
        capture_output=True, text=True)


def _report(*deps):
    return {"dependencies": list(deps), "fixes": []}


def _dep(name, ver, vulns=()):
    return {"name": name, "version": ver, "vulns": list(vulns)}


# ---- the floor: never green over zero packages ------------------------------

def test_an_empty_lock_fails_the_floor(tmp_path):
    lock = tmp_path / "lock.txt"
    lock.write_text("# nothing here\n", encoding="utf-8")
    cp = _run(tmp_path, lock, _fake_audit(tmp_path, _report()))
    assert cp.returncode == 2
    assert not (tmp_path / "args.txt").exists()      # pip-audit was not even run


def test_a_missing_lock_fails_the_floor(tmp_path):
    cp = _run(tmp_path, tmp_path / "nope.txt", _fake_audit(tmp_path, _report()))
    assert cp.returncode == 2


def test_a_lock_below_the_floor_fails(tmp_path):
    cp = _run(tmp_path, _lock(tmp_path, ["a==1"]), _fake_audit(tmp_path, _report(_dep("a", "1"))), floor=2)
    assert cp.returncode == 2


def test_an_audit_that_checked_nothing_fails_even_with_a_full_lock(tmp_path):
    lock = _lock(tmp_path, ["a==1", "b==2"])
    cp = _run(tmp_path, lock, _fake_audit(tmp_path, _report()))      # report lists no packages
    assert cp.returncode == 2


def test_skipped_packages_do_not_count_as_checked(tmp_path):
    lock = _lock(tmp_path, ["a==1", "b==2"])
    rep = _report({"name": "a", "skip_reason": "not on the index"},
                  {"name": "b", "skip_reason": "not on the index"})
    assert _run(tmp_path, lock, _fake_audit(tmp_path, rep)).returncode == 2


# ---- findings and the ignore list -------------------------------------------

def test_a_finding_fails_the_run_and_is_listed(tmp_path):
    lock = _lock(tmp_path, ["a==1", "b==2"])
    rep = _report(_dep("a", "1", [{"id": "GHSA-test-0001", "fix_versions": ["1.1"]}]), _dep("b", "2"))
    cp = _run(tmp_path, lock, _fake_audit(tmp_path, rep, code=1))
    assert cp.returncode == 1
    assert "a==1" in cp.stdout and "GHSA-test-0001" in cp.stdout and "1.1" in cp.stdout


def test_a_clean_report_passes(tmp_path):
    lock = _lock(tmp_path, ["a==1", "b==2"])
    cp = _run(tmp_path, lock, _fake_audit(tmp_path, _report(_dep("a", "1"), _dep("b", "2"))))
    assert cp.returncode == 0


def test_ignored_ids_are_passed_to_the_audit_and_comments_are_skipped(tmp_path):
    lock = _lock(tmp_path, ["a==1", "b==2"])
    _run(tmp_path, lock, _fake_audit(tmp_path, _report(_dep("a", "1"), _dep("b", "2"))),
         ignore="# reviewed\nGHSA-aaaa-0001  # not reachable from the app\n\nPYSEC-2000-1\n")
    args = (tmp_path / "args.txt").read_text()
    assert "--ignore-vuln GHSA-aaaa-0001" in args and "--ignore-vuln PYSEC-2000-1" in args
    assert "reachable" not in args


# DEP-12: the only reviewed entries are the four orjson advisories that have no fixed
# release. Anything else in the file, or these ids once the lock moves past the last
# affected orjson, fails here.
DEP12_ORJSON_IDS = ["PYSEC-2026-4403", "PYSEC-2026-4404", "PYSEC-2026-4405", "PYSEC-2026-4406"]
DEP12_LAST_AFFECTED_ORJSON = (3, 13, 0)


def _orjson_version(lock_text: str) -> tuple:
    for line in lock_text.splitlines():
        if line.startswith("orjson=="):
            ver = line.split("==", 1)[1].split()[0].rstrip("\\").strip()
            return tuple(int(x) for x in ver.split(".")[:3])
    return ()


def _dep12_ids_may_stay(lock_text: str) -> bool:
    ver = _orjson_version(lock_text)
    return bool(ver) and ver <= DEP12_LAST_AFFECTED_ORJSON


# DEP-14: the one pillow advisory (ImageMath, GHSA-rr9w-vmjp-9cg9) with no fixed release.
# It may stay only while the lock's pillow is 13.0.0 or older.
DEP14_PILLOW_IDS = ["CVE-2026-137940"]
DEP14_LAST_AFFECTED_PILLOW = (13, 0, 0)


def _pillow_version(lock_text: str) -> tuple:
    for line in lock_text.splitlines():
        if line.startswith("pillow=="):
            ver = line.split("==", 1)[1].split()[0].rstrip("\\").strip()
            return tuple(int(x) for x in ver.split(".")[:3])
    return ()


def _dep14_ids_may_stay(lock_text: str) -> bool:
    ver = _pillow_version(lock_text)
    return bool(ver) and ver <= DEP14_LAST_AFFECTED_PILLOW


def test_the_tracked_ignore_list_holds_only_the_reviewed_ids():
    text = (ROOT / ".github" / "pip-audit-ignore.txt").read_text(encoding="utf-8")
    assert sorted(lac.read_ignore_ids(text)) == sorted(DEP12_ORJSON_IDS + DEP14_PILLOW_IDS)
    for i in DEP12_ORJSON_IDS + DEP14_PILLOW_IDS:  # each entry carries its reason
        line = next(ln for ln in text.splitlines() if ln.startswith(i))
        assert "#" in line and line.split("#", 1)[1].strip()


def test_the_orjson_ids_must_go_once_the_lock_moves_past_the_affected_versions():
    lock = (ROOT / "requirements-lock.txt").read_text(encoding="utf-8")
    assert _dep12_ids_may_stay(lock), (
        f"the lock pins orjson {_orjson_version(lock) or 'nothing'}: check the advisories "
        "and remove the DEP-12 ids from .github/pip-audit-ignore.txt")


def test_the_pillow_id_must_go_once_the_lock_moves_past_the_affected_version():
    lock = (ROOT / "requirements-lock.txt").read_text(encoding="utf-8")
    assert _dep14_ids_may_stay(lock), (
        f"the lock pins pillow {_pillow_version(lock) or 'nothing'}: check the advisory "
        "and remove the DEP-14 id from .github/pip-audit-ignore.txt")


@pytest.mark.parametrize("lock_text", [
    "pillow==13.0.1 \\\n    --hash=sha256:aa\n",
    "pillow==14.0.0 \\\n    --hash=sha256:aa\n",
    "requests==2.0.0 \\\n    --hash=sha256:aa\n",
])
def test_the_version_check_refuses_a_newer_or_missing_pillow(lock_text):
    assert not _dep14_ids_may_stay(lock_text)


def test_the_version_check_allows_the_affected_pillow():
    assert _dep14_ids_may_stay("pillow==13.0.0 \\\n    --hash=sha256:aa\n")
    assert _dep14_ids_may_stay("pillow==12.9.0 \\\n    --hash=sha256:aa\n")


def test_an_extra_unreviewed_id_in_the_ignore_file_is_not_accepted():   # NEGATIVE
    text = (ROOT / ".github" / "pip-audit-ignore.txt").read_text(encoding="utf-8")
    extra = text + "GHSA-zzzz-0000-0000  # not reviewed\n"
    assert sorted(lac.read_ignore_ids(extra)) != sorted(DEP12_ORJSON_IDS + DEP14_PILLOW_IDS)


@pytest.mark.parametrize("lock_text", [
    "orjson==3.13.1 \\\n    --hash=sha256:aa\n",
    "orjson==4.0.0 \\\n    --hash=sha256:aa\n",
    "requests==2.0.0 \\\n    --hash=sha256:aa\n",
])
def test_the_version_check_refuses_a_newer_or_missing_orjson(lock_text):
    assert not _dep12_ids_may_stay(lock_text)


def test_the_version_check_allows_the_affected_versions():
    assert _dep12_ids_may_stay("orjson==3.12.0 \\\n    --hash=sha256:aa\n")
    assert _dep12_ids_may_stay("orjson==3.13.0 \\\n    --hash=sha256:aa\n")


def test_pin_counter_matches_a_real_hashed_lock():
    n = lac.count_pins((ROOT / "requirements-lock.txt").read_text(encoding="utf-8"))
    assert n >= lac.DEFAULT_FLOOR


def test_the_ci_job_runs_the_script_with_the_pinned_tool():
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "scripts/lock_advisory_check.py" in ci
    assert "pip-audit==" in ci
    assert "PASK_REQUIRE_PIP_AUDIT" in ci


# ---- end to end with the real pip-audit (network) ---------------------------

def _real_audit() -> str | None:
    env = os.environ.get("PIP_AUDIT_BIN")
    return env or shutil.which("pip-audit")


def _need_real(reason: str):
    if os.environ.get("PASK_REQUIRE_PIP_AUDIT") == "1":
        pytest.fail(reason + " (a skip is not allowed in CI)")
    pytest.skip(reason)


def _online() -> bool:
    import socket
    try:
        socket.create_connection(("pypi.org", 443), timeout=5).close()
        return True
    except OSError:
        return False


def test_real_audit_fails_on_a_known_vulnerable_pin(tmp_path):
    exe = _real_audit()
    if not exe:
        _need_real("pip-audit is not installed")
    if not _online():
        _need_real("no network")
    lock = _lock(tmp_path, ["requests==2.19.1"])           # old release with published advisories
    cp = _run(tmp_path, lock, shlex.quote(exe), floor=1)
    assert cp.returncode == 1, cp.stdout + cp.stderr
    assert "requests==2.19.1" in cp.stdout


def test_real_audit_passes_a_current_pin_so_the_failure_above_is_not_blind(tmp_path):
    exe = _real_audit()
    if not exe:
        _need_real("pip-audit is not installed")
    if not _online():
        _need_real("no network")
    # six has no published advisories; one package, floor 1.
    lock = _lock(tmp_path, ["six==1.17.0"])
    cp = _run(tmp_path, lock, shlex.quote(exe), floor=1)
    assert cp.returncode == 0, cp.stdout + cp.stderr


# ---------------------------------------------------------------------------
# DBT-09: a workflow step that pipes pytest into another command (for example
# `| tee`) loses pytest's exit code unless `set -o pipefail` is on, because
# GitHub's default shell is `bash -e` without pipefail. Standard library only:
# this file also runs in the audit venv, which has just pytest and pip-audit.
# ---------------------------------------------------------------------------
_WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"
_PIPEFAIL = re.compile(r"^\s*set\s+-[A-Za-z]*o\s+pipefail\b")
_QUOTED = re.compile(r"\"[^\"]*\"|'[^']*'")
_PIPE = re.compile(r"(?<!\|)\|(?!\|)")


def _run_blocks(text: str):
    """Yield (step name, [logical lines], one_line) for each `run:` step. A trailing
    backslash joins a line to the next one; whole-line comments are dropped. A
    one-line `run: <command>` is read as a block of one line (one_line=True)."""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    name = ""
    i = 0
    while i < len(lines):
        m = re.match(r"^(\s*)(?:-\s+)?name:\s*(.*)$", lines[i])
        if m:
            name = m.group(2).strip()
        m = re.match(r"^(\s*)(?:-\s+)?run:\s*[|>][-+]?\s*$", lines[i])
        if m:
            base = len(m.group(1))
            i += 1
            body = []
            while i < len(lines) and (not lines[i].strip() or
                                      len(lines[i]) - len(lines[i].lstrip()) > base):
                body.append(lines[i])
                i += 1
            logical, cur = [], ""
            for ln in body:
                cur += ln.strip()
                if cur.endswith("\\"):
                    cur = cur[:-1].rstrip() + " "
                    continue
                if cur and not cur.startswith("#"):
                    logical.append(cur)
                cur = ""
            if cur and not cur.startswith("#"):
                logical.append(cur)
            yield name, logical, False
            continue
        m = re.match(r"^\s*(?:-\s+)?run:\s*([^|>\s].*)$", lines[i])
        if m and not m.group(1).startswith("#"):
            yield name, [m.group(1).strip()], True
        i += 1


def _piped_pytest_steps(text: str):
    """Return [(step name, has_pipefail_before_the_pytest_line)] for every step
    whose run block pipes a `-m pytest` command into another command."""
    found = []
    for name, logical, one_line in _run_blocks(text):
        pipefail_seen = False
        for ln in logical:
            if not one_line and _PIPEFAIL.match(ln):
                pipefail_seen = True
                continue
            if "-m pytest" in ln:
                bare = _QUOTED.sub("", ln)
                tail = bare[bare.index("-m pytest"):]
                if _PIPE.search(tail):
                    found.append((name, pipefail_seen))
    return found


def _all_piped_pytest_steps():
    out = []
    for f in sorted(_WORKFLOWS.glob("*.yml")):
        for name, ok in _piped_pytest_steps(f.read_text(encoding="utf-8")):
            out.append((f.name, name, ok))
    return out


def test_NEGATIVE_every_step_that_pipes_pytest_sets_pipefail_first():
    steps = _all_piped_pytest_steps()
    bad = [(f, n) for f, n, ok in steps if not ok]
    assert not bad, f"pytest is piped without `set -o pipefail` before it: {bad}"


def test_the_pipefail_guard_finds_the_advisory_step_and_the_lint_proof_step():
    names = {(f, n) for f, n, _ in _all_piped_pytest_steps()}
    assert ("ci.yml", "The check fails on a vulnerable pin and on an empty lock") in names
    assert ("ci.yml", "The lint fails on an undefined name (and the guard tests ran)") in names


_PIPED = "          python -m pytest t.py -rA -q 2>&1 | tee out.txt\n"


def _step(*body: str) -> str:
    return "    steps:\n      - name: S\n        run: |\n" + "".join(body)


def test_the_pipefail_guard_catches_a_piped_step_without_pipefail():
    assert _piped_pytest_steps(_step(_PIPED)) == [("S", False)]


def test_the_pipefail_guard_accepts_pipefail_before_the_pytest_line():
    assert _piped_pytest_steps(_step("          set -o pipefail\n", _PIPED)) == [("S", True)]
    assert _piped_pytest_steps(_step("          set -euo pipefail\n", _PIPED)) == [("S", True)]


def test_the_pipefail_guard_catches_pipefail_after_the_pytest_line():
    assert _piped_pytest_steps(_step(_PIPED, "          set -o pipefail\n")) == [("S", False)]


def test_the_pipefail_guard_ignores_a_commented_out_pipefail_line():
    assert _piped_pytest_steps(_step("          # set -o pipefail\n", _PIPED)) == [("S", False)]


def test_the_pipefail_guard_does_not_flag_a_redirect_or_an_or_operator():
    redirect = "          python -m pytest t.py > out.txt 2>&1\n"
    either = "          python -m pytest t.py || echo failed\n"
    assert _piped_pytest_steps(_step(redirect)) == []
    assert _piped_pytest_steps(_step(either)) == []


def test_the_pipefail_guard_catches_a_continued_pytest_command_that_is_piped():
    text = _step("          python -m pytest \\\n", "            t.py -rA -q 2>&1 \\\n",
                 "            | tee out.txt\n")
    assert _piped_pytest_steps(text) == [("S", False)]


def test_the_pipefail_guard_reads_crlf_text():
    assert _piped_pytest_steps(_step(_PIPED).replace("\n", "\r\n")) == [("S", False)]


def test_the_pipefail_guard_catches_a_piped_one_line_run_in_both_forms():
    cmd = "python -m pytest t.py -q | tee out.txt"
    named = "    steps:\n      - name: S\n        run: " + cmd + "\n"
    dash = "    steps:\n      - name: S\n        run: x\n      - run: " + cmd + "\n"
    assert _piped_pytest_steps(named) == [("S", False)]
    assert _piped_pytest_steps(dash) == [("S", False)]
    # even with a pipefail in the same line: a one-line step must become a block
    both = "    steps:\n      - name: S\n        run: set -o pipefail; " + cmd + "\n"
    assert _piped_pytest_steps(both) == [("S", False)]


def test_the_pipefail_guard_does_not_flag_a_one_line_run_without_a_pipe():
    one = "    steps:\n      - name: S\n        run: python -m pytest t.py -q\n"
    other = "    steps:\n      - name: S\n        run: echo a | cat\n"
    assert _piped_pytest_steps(one) == []
    assert _piped_pytest_steps(other) == []
