"""PERF-08: the runtime hook that has Windows check the library files side by side.

The hook is loaded with runpy. kernel32 is replaced by a stand-in that counts
what is opened, mapped and closed; the folders are made up under tmp_path.
"""
from __future__ import annotations

import ctypes
import importlib.util
import runpy
import shutil
import sys
import threading
from ctypes import wintypes
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
HOOK = ROOT / "bundling" / "rthook_libraries.py"
SPEC = ROOT / "bundling" / "paskills.spec"
PREFIX = "paskills-libraries-"


class _Function:
    def __init__(self, call):
        self.call = call

    def __call__(self, *args):
        return self.call(*args)


class FakeKernel32:
    """Stands in for ctypes.WinDLL("kernel32")."""

    def __init__(self, *, no_open=(), no_map=(), raises=(), gate=None):
        self.no_open, self.no_map, self.raises = set(no_open), set(no_map), set(raises)
        self.gate = gate
        self.lock = threading.Lock()
        self.asked: list[str] = []
        self.open_handles: dict[int, str] = {}
        self.closed: list[int] = []
        self.running = 0
        self.most_running = 0
        self.next = 100
        self.CreateFileW = _Function(self._open)
        self.CreateFileMappingW = _Function(self._map)
        self.CloseHandle = _Function(self._close)

    def _handle(self, what: str) -> int:
        with self.lock:
            self.next += 1
            self.open_handles[self.next] = what
            return self.next

    def _open(self, path, *_rest):
        name = Path(path).name
        with self.lock:
            self.asked.append(str(path))
        if name in self.no_open:
            return wintypes.HANDLE(-1).value
        return self._handle(name)

    def _map(self, file, *_rest):
        name = self.open_handles[file]
        with self.lock:
            self.running += 1
            self.most_running = max(self.most_running, self.running)
        try:
            if self.gate is not None:
                self.gate.wait(30)
            if name in self.raises:
                raise OSError("made-up failure")
            if name in self.no_map:
                return None
            return self._handle("mapping of " + name)
        finally:
            with self.lock:
                self.running -= 1

    def _close(self, handle):
        with self.lock:
            self.open_handles.pop(handle)  # closing twice is an error
            self.closed.append(handle)
        return 1


def _app(tmp_path: Path, names, *, listing: str | None = None) -> Path:
    app = tmp_path / "_internal"
    app.mkdir()
    for name in names:
        (app / name).parent.mkdir(parents=True, exist_ok=True)
        (app / name).write_bytes(b"x")
    text = "".join(n + "\n" for n in names) if listing is None else listing
    (app / "library_list.txt").write_text(text, encoding="utf-8")
    return app


def _start(monkeypatch, app, kernel32, *, platform="win32", argv=("pa_skills.exe",)):
    monkeypatch.setattr(sys, "platform", platform)
    if app is None:
        monkeypatch.delattr(sys, "_MEIPASS", raising=False)
    else:
        monkeypatch.setattr(sys, "_MEIPASS", str(app), raising=False)
    monkeypatch.setattr(sys, "argv", list(argv))
    monkeypatch.setattr(ctypes, "WinDLL", lambda *a, **k: kernel32, raising=False)
    runpy.run_path(str(HOOK))


def _threads():
    return [t for t in threading.enumerate() if t.name.startswith(PREFIX)]


def _finish():
    for thread in _threads():
        thread.join(30)
    assert not _threads()


@pytest.mark.parametrize("platform, has_root, argv", [
    ("linux", True, ("pa_skills",)),
    ("win32", False, ("pa_skills.exe",)),
    ("win32", True, ("pa_skills.exe", "x.py")),
    ("win32", True, ("pa_skills.exe", "C:\\a\\X.PY", "more")),
])
def test_does_nothing_when_it_should_not(tmp_path, monkeypatch, platform, has_root, argv):
    app = _app(tmp_path, ["a.dll"])
    kernel32 = FakeKernel32()
    opened, started = [], []
    real_open = open
    monkeypatch.setattr("builtins.open",
                        lambda f, *a, **k: (opened.append(f), real_open(f, *a, **k))[1])
    monkeypatch.setattr(threading.Thread, "start", lambda self: started.append(self.name))
    _start(monkeypatch, app if has_root else None, kernel32, platform=platform, argv=argv)
    assert started == [] and kernel32.asked == []
    assert not [f for f in opened if str(f).startswith(str(app))]


def test_every_file_once_and_no_more_than_eight_at_a_time(tmp_path, monkeypatch):
    names = [f"lib{n}.dll" for n in range(40)] + ["sub/dir/mod.pyd"]
    app = _app(tmp_path, names)
    gate = threading.Event()
    kernel32 = FakeKernel32(gate=gate)
    _start(monkeypatch, app, kernel32, argv=("pa_skills.exe", "--no-window"))
    # Back here although every check is still waiting: the hook did not wait.
    try:
        workers = _threads()
        assert len(workers) == 8 and all(t.daemon for t in workers)
    finally:
        gate.set()
    _finish()
    assert sorted(Path(p) for p in kernel32.asked) == sorted(app / n for n in names)
    assert kernel32.most_running <= 8
    assert kernel32.open_handles == {}
    assert len(kernel32.closed) == 2 * len(names)


@pytest.mark.parametrize("listing", [
    None,  # no list at all
    "",
    b"\xff\xfe\x00 not utf-8 \x80",
    "..\\outside.dll\nsub/../../outside.dll\n",
    "/abs.dll\n\\abs.dll\nC:\\windows\\abs.dll\nD:abs.pyd\n",
    "library.exe\nnotes.txt\n\n",
])
def test_a_bad_list_is_ignored(tmp_path, monkeypatch, capsys, listing):
    app = _app(tmp_path, ["good.dll"])
    if listing is None:
        (app / "library_list.txt").unlink()
    elif isinstance(listing, bytes):
        (app / "library_list.txt").write_bytes(listing)
    else:
        (app / "library_list.txt").write_text(listing, encoding="utf-8")
    kernel32 = FakeKernel32()
    _start(monkeypatch, app, kernel32)
    _finish()
    assert kernel32.asked == []
    out = capsys.readouterr()
    assert out.out == "" and out.err == ""


def test_bad_lines_do_not_stop_the_good_ones(tmp_path, monkeypatch):
    app = _app(tmp_path, ["good.dll"], listing="../x.dll\nx.exe\ngood.dll\n")
    kernel32 = FakeKernel32()
    _start(monkeypatch, app, kernel32)
    _finish()
    assert [Path(p) for p in kernel32.asked] == [app / "good.dll"]


def test_one_failing_file_does_not_stop_the_others(tmp_path, monkeypatch, capsys):
    names = ["no_open.dll", "no_map.dll", "raises.dll"] + [f"ok{n}.dll" for n in range(30)]
    app = _app(tmp_path, names)
    kernel32 = FakeKernel32(no_open={"no_open.dll"}, no_map={"no_map.dll"},
                            raises={"raises.dll"})
    _start(monkeypatch, app, kernel32)
    _finish()
    assert len(kernel32.asked) == len(names)
    assert kernel32.open_handles == {}  # every handle that was opened is closed
    assert len(kernel32.closed) == 2 * 30 + 2
    out = capsys.readouterr()
    assert out.out == "" and out.err == ""


def test_a_broken_kernel32_is_ignored(tmp_path, monkeypatch):
    app = _app(tmp_path, ["a.dll"])
    _start(monkeypatch, app, None)  # WinDLL gives nothing usable
    _finish()


@pytest.mark.skipif(sys.platform != "win32", reason="real system calls")
def test_real_library_is_mapped_and_can_be_deleted(tmp_path, monkeypatch):
    source = Path(importlib.util.find_spec("_queue").origin)
    assert source.suffix == ".pyd"
    app = tmp_path / "_internal"
    app.mkdir()
    copy = app / "copy.pyd"
    shutil.copyfile(source, copy)
    (app / "library_list.txt").write_text("copy.pyd\n", encoding="utf-8")
    mapped = []
    real_windll = ctypes.WinDLL

    def windll(*args, **kwargs):
        kernel32 = real_windll(*args, **kwargs)
        real = kernel32.CreateFileMappingW

        class Seen:
            def __call__(self, *call):
                result = real(*call)
                mapped.append(result)
                return result

            argtypes = property(lambda s: real.argtypes,
                                lambda s, v: setattr(real, "argtypes", v))
            restype = property(lambda s: real.restype,
                               lambda s, v: setattr(real, "restype", v))

        kernel32.CreateFileMappingW = Seen()
        return kernel32

    monkeypatch.setattr(sys, "_MEIPASS", str(app), raising=False)
    monkeypatch.setattr(sys, "argv", ["pa_skills.exe"])
    monkeypatch.setattr(ctypes, "WinDLL", windll)
    runpy.run_path(str(HOOK))
    _finish()
    assert len(mapped) == 1 and mapped[0]
    copy.unlink()
    assert not copy.exists()


# ── build.py and the spec ────────────────────────────────────────────────────

@pytest.fixture
def build():
    spec = importlib.util.spec_from_file_location("perf08_build", ROOT / "bundling" / "build.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
        yield module
    finally:
        sys.modules.pop(spec.name, None)


class Log:
    def __init__(self):
        self.errors: list[str] = []

    def ok(self, _text):
        pass

    def err(self, text):
        self.errors.append(text)


def test_list_holds_the_libraries_largest_first(tmp_path, build):
    internal = tmp_path / "_internal"
    for name, size in {"small.dll": 1, "sub/big.PYD": 30, "a/b/middle.pyd": 20,
                       "note.txt": 99, "prog.exe": 99, "base.zip": 99}.items():
        (internal / name).parent.mkdir(parents=True, exist_ok=True)
        (internal / name).write_bytes(b"x" * size)
    (internal / "folder.dll").mkdir()
    out = build.write_library_list(tmp_path, Log())
    assert out == internal / "library_list.txt"
    assert out.read_bytes() == b"sub/big.PYD\na/b/middle.pyd\nsmall.dll\n"


def test_an_empty_list_stops_the_build(tmp_path, build):
    (tmp_path / "_internal").mkdir()
    (tmp_path / "_internal" / "note.txt").write_text("x", encoding="utf-8")
    log = Log()
    with pytest.raises(SystemExit) as stop:
        build.write_library_list(tmp_path, log)
    assert stop.value.code == 2 and log.errors
    assert not (tmp_path / "_internal" / "library_list.txt").exists()


def test_step4_writes_the_list():
    source = (ROOT / "bundling" / "build.py").read_text(encoding="utf-8")
    body = source[source.index("def step4_run_pyinstaller("):]
    body = body[:body.index("\ndef ")]
    assert body.index("shutil.copytree(src_dir, dest)") < body.index("write_library_list(dest, log)")


def test_spec_names_both_hooks_in_this_order():
    source = SPEC.read_text(encoding="utf-8")
    hooks = source[source.index("runtime_hooks=["):]
    hooks = hooks[:hooks.index("],")]
    assert hooks.index("rthook_agents.py") < hooks.index("rthook_libraries.py")
