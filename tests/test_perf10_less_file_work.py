"""PERF-10: less file work during the start of the packaged app.

a) one shared program file for the module archive; b) gradio's .pyi step does
nothing. The archive module and the package "gradio" used here are made up,
except in the last tests, which use the installed gradio in a child process.
"""
from __future__ import annotations

import builtins
import hashlib
import importlib
import importlib.machinery
import json
import os
import subprocess
import sys
import threading
import time
import types
import zlib
from pathlib import Path

import pytest

from ui import _startup_fast as sf

ROOT = Path(__file__).resolve().parent.parent
MODULES = 50

# The part of PyInstaller's pyimod01_archive that matters here, same text.
ARCHIVE_SOURCE = '''
import zlib


class ZlibArchiveReader:
    def __init__(self, filename, toc):
        self._filename = filename
        self._start_offset = 0
        self.toc = toc

    def extract(self, name):
        entry_offset, entry_length = self.toc[name]
        try:
            with open(self._filename, "rb") as fp:
                fp.seek(self._start_offset + entry_offset)
                obj = fp.read(entry_length)
        except FileNotFoundError:
            raise SystemExit("moved or deleted")
        return zlib.decompress(obj)
'''


class Archive:
    def __init__(self, tmp_path, monkeypatch):
        self.program = tmp_path / "pa_skills.exe"
        self.data = {f"m{n}": f"module {n} ".encode() * (50 + n) for n in range(MODULES)}
        toc, blob = {}, b""
        for name, raw in self.data.items():
            packed = zlib.compress(raw)
            toc[name] = (len(blob), len(packed))
            blob += packed
        self.program.write_bytes(blob)
        self.module = types.ModuleType("pyimod01_archive")
        exec(compile(ARCHIVE_SOURCE, "pyimod01_archive", "exec"), self.module.__dict__)
        monkeypatch.setitem(sys.modules, "pyimod01_archive", self.module)
        monkeypatch.setattr(sys, "executable", str(self.program))
        monkeypatch.setattr(sys, "frozen", True, raising=False)
        self.reader = self.module.ZlibArchiveReader(str(self.program), toc)

    def read_all(self, threads: int = 8) -> dict:
        got: dict = {}
        errors: list = []

        def work(names):
            try:
                for name in names:
                    got[name] = self.reader.extract(name)
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        names = list(self.data)
        workers = [threading.Thread(target=work, args=(names[i::threads],))
                   for i in range(threads)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(30)
        assert not errors, errors
        return got


class Opens:
    """Counts real opens made through builtins.open."""

    def __init__(self, monkeypatch, path, wrap=None):
        self.files: list = []
        real = builtins.open

        def counting(file, *args, **kwargs):
            handle = real(file, *args, **kwargs)
            if str(file) == str(path):
                if wrap is not None and not self.files:
                    handle = wrap(handle)
                self.files.append(handle)
            return handle

        monkeypatch.setattr(builtins, "open", counting)


@pytest.fixture(autouse=True)
def _no_share_left_behind():
    yield
    sf.release_module_archive()
    sys.meta_path[:] = [f for f in sys.meta_path if not isinstance(f, sf._StubFinder)]


def test_eight_threads_get_the_same_bytes_from_one_open(tmp_path, monkeypatch):
    archive = Archive(tmp_path, monkeypatch)
    plain = archive.read_all()
    opens = Opens(monkeypatch, archive.program)
    assert sf.share_module_archive() is True
    assert sf.share_module_archive() is True  # a second call changes nothing
    assert "open" in vars(archive.module)
    assert archive.read_all() == plain == archive.data
    assert len(opens.files) == 1


def test_other_files_and_modes_go_to_the_real_open(tmp_path, monkeypatch):
    archive = Archive(tmp_path, monkeypatch)
    other = tmp_path / "other.txt"
    other.write_text("hello", encoding="utf-8")
    sf.share_module_archive()
    stand_in = vars(archive.module)["open"]
    with stand_in(str(other), "r", encoding="utf-8") as handle:
        assert handle.read() == "hello"
    with stand_in(str(other), "rb") as handle:
        assert type(handle).__name__ == "BufferedReader"
    with stand_in(str(archive.program), "r", errors="replace") as handle:
        assert type(handle).__name__ == "TextIOWrapper"
    # Without "with" the object behaves like a file of its own.
    handle = stand_in(str(archive.program), "rb")
    assert handle.read(4) == archive.program.read_bytes()[:4]
    handle.close()
    assert archive.read_all() == archive.data


@pytest.mark.parametrize("failing", ["read", "seek"])
def test_an_error_of_the_shared_file_still_gives_the_right_bytes(
        tmp_path, monkeypatch, failing):
    archive = Archive(tmp_path, monkeypatch)

    class Failing:
        def __init__(self, handle):
            self.handle = handle

        def __getattr__(self, name):
            if name == failing:
                def broken(*_args):
                    raise OSError("made-up failure")
                return broken
            return getattr(self.handle, name)

    opens = Opens(monkeypatch, archive.program, wrap=Failing)
    sf.share_module_archive()
    assert archive.read_all() == archive.data
    # one shared file, then a file of its own for every read
    assert len(opens.files) == 1 + MODULES


def test_release_gives_the_file_back(tmp_path, monkeypatch):
    archive = Archive(tmp_path, monkeypatch)
    opens = Opens(monkeypatch, archive.program)
    sf.share_module_archive()
    archive.reader.extract("m1")
    shared = opens.files[0]
    assert not shared.closed
    sf.release_module_archive()
    sf.release_module_archive()
    assert "open" not in vars(archive.module)
    assert shared.closed
    assert archive.read_all() == archive.data  # further modules load
    assert all(handle.closed for handle in opens.files)
    moved = archive.program.with_suffix(".old")
    os.rename(archive.program, moved)
    assert moved.exists()


def test_the_timer_releases_on_its_own(tmp_path, monkeypatch):
    archive = Archive(tmp_path, monkeypatch)
    monkeypatch.setattr(sf, "RELEASE_AFTER_SECONDS", 0.2)
    sf.share_module_archive()
    archive.reader.extract("m1")
    for _ in range(100):
        if "open" not in vars(archive.module):
            break
        time.sleep(0.05)
    assert "open" not in vars(archive.module)
    assert not sf.module_archive_shared()


def test_nothing_changes_outside_the_packaged_app(tmp_path, monkeypatch):
    archive = Archive(tmp_path, monkeypatch)
    monkeypatch.delattr(sys, "frozen")
    assert sf.share_module_archive() is False
    assert "open" not in vars(archive.module)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.delitem(sys.modules, "pyimod01_archive")
    assert sf.share_module_archive() is False
    assert "open" not in vars(archive.module)


# -- b) the .pyi step -------------------------------------------------------

COMPONENT_META = '''
ran = []


def create_or_modify_pyi(name):
    ran.append(name)


class Meta(type):
    def __new__(mcs, name, bases, body):
        cls = super().__new__(mcs, name, bases, body)
        create_or_modify_pyi(name)
        return cls
'''
EVENTS = '''
from gradio.component_meta import create_or_modify_pyi

create_or_modify_pyi("BlocksEvents")
'''
COMPONENTS = '''
from gradio.component_meta import Meta


class Textbox(metaclass=Meta):
    pass
'''


class _MadeUpFirst:
    """Finds "gradio" in the made-up folder before anywhere else."""

    def __init__(self, folder):
        self.folder = str(folder)

    def find_spec(self, fullname, path=None, target=None):
        if fullname != "gradio":
            return None
        return importlib.machinery.PathFinder.find_spec(fullname, [self.folder])


def _made_up_gradio(tmp_path, monkeypatch, *, version="6.33.0", meta=COMPONENT_META):
    package = tmp_path / "gradio"
    package.mkdir()
    (package / "__init__.py").write_text("", encoding="utf-8")
    (package / "component_meta.py").write_text(meta, encoding="utf-8")
    (package / "blocks_events.py").write_text(EVENTS, encoding="utf-8")
    (package / "components.py").write_text(COMPONENTS, encoding="utf-8")
    if version is not None:
        (package / "package.json").write_text(json.dumps({"version": version}),
                                              encoding="utf-8")
    saved = {n: sys.modules.pop(n) for n in list(sys.modules)
             if n == "gradio" or n.startswith("gradio.")}
    monkeypatch.setattr(sys, "meta_path", [_MadeUpFirst(tmp_path), *sys.meta_path])
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    importlib.invalidate_caches()

    def restore():
        for name in [n for n in sys.modules if n == "gradio" or n.startswith("gradio.")]:
            del sys.modules[name]
        sys.modules.update(saved)
        importlib.invalidate_caches()

    return restore


def _finders():
    return [f for f in sys.meta_path if isinstance(f, sf._StubFinder)]


def test_tested_version_skips_the_stub_step(tmp_path, monkeypatch):
    restore = _made_up_gradio(tmp_path, monkeypatch)
    try:
        assert sf.skip_stub_files() is True
        assert "gradio" not in sys.modules  # the version was read without it
        events = importlib.import_module("gradio.blocks_events")
        components = importlib.import_module("gradio.components")
        meta = sys.modules["gradio.component_meta"]
        assert meta.ran == []
        assert events.create_or_modify_pyi is meta.create_or_modify_pyi
        assert isinstance(components.Textbox, meta.Meta)
        assert type(meta.__loader__).__name__ != "_ReplaceStubStep"
        assert meta.__spec__.loader is meta.__loader__
        assert _finders() == []
    finally:
        restore()


@pytest.mark.parametrize("version", ["6.34.0", None])
def test_other_version_keeps_the_stock_step(tmp_path, monkeypatch, version):
    restore = _made_up_gradio(tmp_path, monkeypatch, version=version)
    try:
        assert sf.skip_stub_files() is False
        importlib.import_module("gradio.blocks_events")
        importlib.import_module("gradio.components")
        assert sys.modules["gradio.component_meta"].ran == ["BlocksEvents", "Textbox"]
        assert _finders() == []
    finally:
        restore()


def test_module_without_the_function_is_left_alone(tmp_path, monkeypatch):
    restore = _made_up_gradio(tmp_path, monkeypatch, meta="ran = []\n")
    try:
        assert sf.skip_stub_files() is True
        meta = importlib.import_module("gradio.component_meta")
        assert not hasattr(meta, "create_or_modify_pyi")
        assert _finders() == []
    finally:
        restore()


def test_hook_is_gone_when_the_import_fails(tmp_path, monkeypatch):
    restore = _made_up_gradio(tmp_path, monkeypatch,
                              meta="raise RuntimeError('made-up failure')\n")
    try:
        assert sf.skip_stub_files() is True
        with pytest.raises(RuntimeError):
            importlib.import_module("gradio.component_meta")
        assert _finders() == []
    finally:
        restore()


def test_no_stub_hook_outside_the_packaged_app(tmp_path, monkeypatch):
    restore = _made_up_gradio(tmp_path, monkeypatch)
    try:
        monkeypatch.delattr(sys, "frozen")
        assert sf.skip_stub_files() is False
        assert _finders() == []
    finally:
        restore()


# -- with the installed gradio ----------------------------------------------

REAL = '''
import json, sys
sys.frozen = True
from ui import _startup_fast as sf
applied = sf.skip_stub_files()
import gradio as gr
import gradio.component_meta as meta
with gr.Blocks() as blocks:
    box = gr.Textbox()
print("RESULT " + json.dumps({
    "version": gr.__version__,
    "applied": applied,
    "function": meta.create_or_modify_pyi.__name__,
    "box": type(box).__name__,
    "blocks": type(blocks).__name__,
}))
'''


def _stub_state() -> dict:
    import importlib.util

    folder = Path(importlib.util.find_spec("gradio").submodule_search_locations[0])
    return {p: (p.stat().st_mtime_ns, hashlib.sha256(p.read_bytes()).hexdigest())
            for p in folder.rglob("*.pyi")}


STOCK_STEP = {"applied": False, "function": "create_or_modify_pyi"}
SKIPPED_STEP = {"applied": True, "function": "_no_stub_file"}


def _expected_step(version, env=None) -> dict:
    """What the start has to do with the installed gradio.

    DEP-17: the weekly compatibility check installs the loose pins, so it can
    meet a gradio nobody has tried yet. There, and only there, the stock step is
    the right answer for such a version. Everywhere else an untried version
    fails the test, so a new gradio is tried before it reaches the lock file.
    """
    env = os.environ if env is None else env
    if env.get("PA_COMPAT_LOOSE_PINS") == "1" and version not in sf.TESTED_GRADIO:
        return STOCK_STEP
    return SKIPPED_STEP


@pytest.mark.parametrize("env", [{}, {"PA_COMPAT_LOOSE_PINS": "0"}, {"PA_COMPAT_LOOSE_PINS": ""}])
def test_an_untried_gradio_still_fails_outside_the_weekly_check(env):  # NEGATIVE
    assert _expected_step("9.9.9", env) == SKIPPED_STEP


def test_the_weekly_check_accepts_the_stock_step_for_an_untried_gradio_only():  # NEGATIVE
    weekly = {"PA_COMPAT_LOOSE_PINS": "1"}
    assert _expected_step("9.9.9", weekly) == STOCK_STEP
    for version in sf.TESTED_GRADIO:
        assert _expected_step(version, weekly) == SKIPPED_STEP


def test_real_gradio_imports_and_writes_no_stub_file():
    before = _stub_state()
    env = dict(os.environ, PYTHONPATH=str(ROOT), PYTHONDONTWRITEBYTECODE="1")
    result = subprocess.run([sys.executable, "-c", REAL], cwd=str(ROOT), env=env,
                            capture_output=True, text=True, encoding="utf-8",
                            errors="replace", timeout=600)
    assert result.returncode == 0, result.stderr
    line = next(x for x in result.stdout.splitlines() if x.startswith("RESULT "))
    found = json.loads(line[7:])
    expected = _expected_step(found.pop("version"))
    assert found == {**expected, "box": "Textbox", "blocks": "Blocks"}
    if expected["applied"]:  # the stock step may write its files
        assert _stub_state() == before


def test_source_order_in_webui():
    source = (ROOT / "ui" / "webui.py").read_text(encoding="utf-8")
    gradio = source.index("\nimport gradio as gr\n")
    start = source.index("from ui import _startup_fast")
    assert start < source.index("_startup_fast.share_module_archive()") < gradio
    assert start < source.index("_startup_fast.skip_stub_files()") < gradio
    # and the share is ended on each way of starting
    assert source.count("_release_archive()") >= 3
    assert "_release_when_serving(f\"http://127.0.0.1:{port}\")" in source
