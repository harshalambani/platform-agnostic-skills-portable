"""PERF-04 A: cheap start-up wins that need no change to any tab.

Three things, each used only on versions it was measured and tested on, and
each falling back to the stock path on any other version:

1. The SSL context httpx builds on every Client() (about 0.85s: certifi is
   re-read each time) is built once in a background thread right after the
   gradio import (overlapping the tab build), and handed to httpx.
2. ``Blocks.__exit__`` builds the config and the web app, and launch() builds
   both again. For the launched app the first build is skipped.
3. launch(_frontend=False) skips gradio's own localhost probe; the window code
   already waits for the server with one request.

PERF-10, packaged app only, two kinds of file work during the start:

4. PyInstaller opens the program file again for every module it loads. While the
   app starts, one open file is shared instead; afterwards it is closed, so the
   program file can again be moved or renamed while the app runs.
5. gradio parses every component's source to keep a .pyi file up to date, which
   only editors read. That step is replaced by one that does nothing.
"""
from __future__ import annotations

import contextlib
import importlib.abc
import importlib.util
import json
import os
import sys
import threading

# Versions this was measured and tested on. Anything else uses the stock path.
TESTED_GRADIO = frozenset({"6.34.0", "6.33.0", "6.32.0", "6.29.0"})
TESTED_HTTPX = frozenset({"0.28.1"})

_SSL: dict = {}
_SSL_THREAD: threading.Thread | None = None
_ssl_installed = False


def _warm_ssl() -> None:
    try:
        import ssl  # noqa: PLC0415

        import certifi  # noqa: PLC0415
        _SSL["ctx"] = ssl.create_default_context(cafile=certifi.where())
    except Exception:  # noqa: BLE001 - a missed head start is not an error
        pass


def start_ssl_warm() -> threading.Thread:
    """Start building the SSL context in the background (idempotent)."""
    global _SSL_THREAD
    if _SSL_THREAD is None:
        _SSL_THREAD = threading.Thread(target=_warm_ssl, name="pa-ssl-warm", daemon=True)
        _SSL_THREAD.start()
    return _SSL_THREAD


def _ssl_env_overrides() -> bool:
    return bool(os.environ.get("SSL_CERT_FILE") or os.environ.get("SSL_CERT_DIR"))


def install_ssl_cache() -> bool:
    """Make httpx reuse the warmed context. False when it does not apply."""
    global _ssl_installed
    if _ssl_installed:
        return True
    try:
        import httpx  # noqa: PLC0415
        import httpx._config as _cfg  # noqa: PLC0415
        import httpx._transports.default as _dflt  # noqa: PLC0415
        if httpx.__version__ not in TESTED_HTTPX or _SSL_THREAD is None:
            return False
        orig = _cfg.create_ssl_context

        def cached(verify=True, cert=None, trust_env=True):
            if verify is True and cert is None and not _ssl_env_overrides():
                _SSL_THREAD.join()
                ctx = _SSL.get("ctx")
                if ctx is not None:
                    return ctx
            return orig(verify=verify, cert=cert, trust_env=trust_env)

        _dflt.create_ssl_context = cached
        _ssl_installed = True
        return True
    except Exception:  # noqa: BLE001
        return False


def gradio_is_tested(gr) -> bool:
    return getattr(gr, "__version__", "") in TESTED_GRADIO


_tls = threading.local()


@contextlib.contextmanager
def skip_exit_build(gr, enabled: bool = True):
    """While active, ``Blocks.__exit__`` skips its config and web-app build.

    Yields True when the skip is active. Inactive (stock behaviour) when
    *enabled* is False or the gradio version is not one that was tested."""
    if not enabled or not gradio_is_tested(gr):
        yield False
        return
    import gradio.blocks as _blocks  # noqa: PLC0415
    import gradio.routes as _routes  # noqa: PLC0415
    orig_exit = _blocks.Blocks.__exit__
    orig_cfg = _blocks.Blocks.get_config_file
    orig_app = _routes.App.create_app

    def exit_(self, *a, **k):
        _tls.in_exit = True
        try:
            return orig_exit(self, *a, **k)
        finally:
            _tls.in_exit = False

    def cfg(self):
        if getattr(_tls, "in_exit", False):
            return getattr(self, "config", None) or {}
        return orig_cfg(self)

    def app_(*a, **k):
        if getattr(_tls, "in_exit", False) and k.get("mcp_server", None) is False:
            return None
        return orig_app(*a, **k)

    _blocks.Blocks.__exit__ = exit_
    _blocks.Blocks.get_config_file = cfg
    _routes.App.create_app = staticmethod(app_)
    try:
        yield True
    finally:
        _blocks.Blocks.__exit__ = orig_exit
        _blocks.Blocks.get_config_file = orig_cfg
        _routes.App.create_app = orig_app
        _tls.in_exit = False


# -- PERF-10 a: one open program file during the start ----------------------

ARCHIVE_MODULE = "pyimod01_archive"
RELEASE_AFTER_SECONDS = 60.0  # the share ends by then, however the start went
_share_lock = threading.Lock()
_share: "_SharedArchive | None" = None


class _SharedArchive:
    """The program file, opened once and lent to one reader at a time."""

    def __init__(self, module, path: str, real_open):
        self.module = module
        self.path = path
        self.real_open = real_open
        self.lock = threading.RLock()
        self.file = None
        self.borrowed = False
        self.broken = False    # an error: the real open from then on
        self.released = False
        self.timer: threading.Timer | None = None

    def open(self, file, mode="r", *args, **kwargs):
        """Stands in for the built-in open inside the archive module."""
        if (mode == "rb" and not args and not kwargs and not self.broken
                and not self.released and isinstance(file, str)
                and os.path.normcase(file) == self.path):
            return _Borrowed(self, file)
        return self.real_open(file, mode, *args, **kwargs)


class _Borrowed:
    """What the stand-in returns for the program file in mode "rb".

    Inside ``with`` it lends the shared file. Used any other way it opens a
    file of its own and passes the call on."""

    def __init__(self, shared: _SharedArchive, path: str):
        self._shared = shared
        self._path = path
        self._own = None
        self._holds = False    # this reader has the lock
        self._lent = False     # and the shared file
        self._at: tuple = (0,)

    def __enter__(self):
        shared = self._shared
        shared.lock.acquire()
        self._holds = True
        # `borrowed`: a second read started by the same thread while the first
        # one runs must not move the shared file under it.
        if not (shared.released or shared.broken or shared.borrowed):
            try:
                if shared.file is None:
                    shared.file = shared.real_open(self._path, "rb")
                shared.borrowed = self._lent = True
                return self
            except OSError:
                shared.broken = True
        try:
            self._own = shared.real_open(self._path, "rb")
        except BaseException:
            self._give_back()
            raise
        return self

    def __exit__(self, *exc):
        try:
            if self._own is not None:
                self._own.close()
                self._own = None
        finally:
            self._give_back()
        return False

    def _give_back(self):
        if self._lent:
            self._shared.borrowed = self._lent = False
        if self._holds:
            self._holds = False
            self._shared.lock.release()

    def _file(self):
        if self._own is None and not self._lent:
            self._own = self._shared.real_open(self._path, "rb")
        return self._own if self._own is not None else self._shared.file

    def _again_with_own_file(self):
        """The shared file failed: stop sharing, read from a file of our own."""
        self._shared.broken = True
        self._own = self._shared.real_open(self._path, "rb")
        self._own.seek(*self._at)

    def seek(self, *args):
        self._at = args
        try:
            return self._file().seek(*args)
        except Exception:  # noqa: BLE001
            if not self._lent or self._own is not None:
                raise
            self._again_with_own_file()
            return self._own.tell()

    def read(self, *args):
        try:
            return self._file().read(*args)
        except Exception:  # noqa: BLE001
            if not self._lent or self._own is not None:
                raise
            self._again_with_own_file()
            return self._own.read(*args)

    def __iter__(self):
        return iter(self._file())

    def __getattr__(self, name):
        return getattr(self._file(), name)


def share_module_archive() -> bool:
    """Share one open program file for the imports of the start. False when it
    does not apply (not the packaged app, or no such archive module)."""
    global _share
    try:
        if not getattr(sys, "frozen", False):
            return False
        module = sys.modules.get(ARCHIVE_MODULE)
        if module is None:
            return False
        with _share_lock:
            if _share is not None:
                return True
            if "open" in vars(module):
                return False
            shared = _SharedArchive(module, os.path.normcase(sys.executable), open)
            shared.timer = threading.Timer(RELEASE_AFTER_SECONDS, release_module_archive)
            shared.timer.daemon = True
            shared.timer.start()
            module.open = shared.open
            _share = shared
        return True
    except Exception:  # noqa: BLE001 - a missed head start is not an error
        return False


def module_archive_shared() -> bool:
    return _share is not None


def release_module_archive() -> None:
    """End the share and close the file. Safe to call more than once."""
    global _share
    with _share_lock:
        shared, _share = _share, None
    if shared is None:
        return
    with shared.lock:  # waits for a read that is running
        shared.released = True
        vars(shared.module).pop("open", None)
        if shared.file is not None:
            with contextlib.suppress(OSError):
                shared.file.close()
            shared.file = None
    if shared.timer is not None:
        shared.timer.cancel()


# -- PERF-10 b: gradio's .pyi files are left alone ---------------------------

STUB_MODULE = "gradio.component_meta"
STUB_FUNCTION = "create_or_modify_pyi"


def _no_stub_file(*_args, **_kwargs) -> None:
    return None


class _ReplaceStubStep(importlib.abc.Loader):
    """Loads gradio.component_meta as usual, then replaces the one function."""

    def __init__(self, loader):
        self.loader = loader

    def create_module(self, spec):
        return self.loader.create_module(spec)

    def exec_module(self, module):
        # The module keeps its own loader, as if this one had never been there.
        module.__spec__.loader = module.__loader__ = self.loader
        self.loader.exec_module(module)
        if STUB_FUNCTION in vars(module):
            setattr(module, STUB_FUNCTION, _no_stub_file)


class _StubFinder(importlib.abc.MetaPathFinder):
    """Waits for gradio.component_meta and leaves sys.meta_path when it comes."""

    def find_spec(self, fullname, path=None, target=None):
        if fullname != STUB_MODULE:
            return None
        with contextlib.suppress(ValueError):
            sys.meta_path.remove(self)
        spec = importlib.util.find_spec(fullname)
        if spec is None or spec.loader is None or not hasattr(spec.loader, "exec_module"):
            return None
        spec.loader = _ReplaceStubStep(spec.loader)
        return spec


def _gradio_version() -> str:
    """The version from gradio's package.json, as gradio reads it itself
    (gradio/utils.py get_package_version), without importing gradio."""
    try:
        spec = importlib.util.find_spec("gradio")
        folder = list(spec.submodule_search_locations)[0]
        with open(os.path.join(folder, "package.json"), encoding="utf-8") as handle:
            return json.loads(handle.read().strip()).get("version", "")
    except Exception:  # noqa: BLE001
        return ""


def skip_stub_files() -> bool:
    """Keep gradio from parsing its components to write .pyi files. Call before
    gradio is imported. False when it does not apply."""
    try:
        if (not getattr(sys, "frozen", False) or STUB_MODULE in sys.modules
                or _gradio_version() not in TESTED_GRADIO):
            return False
        sys.meta_path.insert(0, _StubFinder())
        return True
    except Exception:  # noqa: BLE001
        return False
