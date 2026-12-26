"""
PERF-08: runtime hook for PyInstaller. Ask Windows to check the app's library
files side by side at the start.

The first time a .dll or .pyd is loaded after a while, Windows and the virus
scanner check it, one file at a time, as the imports come to need them. Here
each file is mapped as a program image from a few threads and closed again, so
the same checks happen earlier and next to each other. No code of a library
runs and Python's loader is not involved.

This is only a head start: the hook returns at once, never waits for the
threads, and on any failure says nothing and leaves the start as it was. The
list of files is written at build time (bundling/build.py, step 4).
"""


def _start_library_checks():
    import os
    import sys

    root = getattr(sys, "_MEIPASS", None)
    if sys.platform != "win32" or not root:
        return
    if len(sys.argv) > 1 and sys.argv[1].lower().endswith(".py"):
        return  # a helper program: it loads only a few of them

    import ctypes
    import threading
    from ctypes import wintypes

    # Why 8: with 8 threads a first start was about 4.5 s shorter in the packaged
    # app; with 32 threads the PC ran out of memory.
    threads = 8

    def wanted(line):
        if not line.lower().endswith((".dll", ".pyd")):
            return False
        # Only relative paths that stay inside the app's folder.
        return not (line.startswith(("/", "\\")) or ".." in line or ":" in line)

    with open(os.path.join(root, "library_list.txt"), encoding="utf-8") as handle:
        lines = handle.read().splitlines()
    paths = [os.path.join(root, line) for line in lines if wanted(line)]
    if not paths:
        return

    # A WinDLL of its own, so the argument types set here change nothing for
    # other users of kernel32.
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    create_file = kernel32.CreateFileW
    create_file.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                            wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD,
                            wintypes.HANDLE]
    create_file.restype = wintypes.HANDLE
    create_mapping = kernel32.CreateFileMappingW
    create_mapping.argtypes = [wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD,
                               wintypes.DWORD, wintypes.DWORD, wintypes.LPCWSTR]
    create_mapping.restype = wintypes.HANDLE
    close = kernel32.CloseHandle
    close.argtypes = [wintypes.HANDLE]
    close.restype = wintypes.BOOL
    invalid = wintypes.HANDLE(-1).value

    def check(path):
        # GENERIC_READ | GENERIC_EXECUTE, share read and delete, OPEN_EXISTING
        file = create_file(path, 0xA0000000, 5, None, 3, 0, None)
        if file is None or file == invalid:
            return
        try:
            # PAGE_EXECUTE_READ | SEC_IMAGE
            mapping = create_mapping(file, None, 0x1000020, 0, 0, None)
            if mapping:
                close(mapping)
        finally:
            close(file)

    todo = iter(paths)
    lock = threading.Lock()

    def work():
        while True:
            with lock:
                path = next(todo, None)
            if path is None:
                return
            try:
                check(path)
            except Exception:  # noqa: BLE001 - one file never stops the others
                pass

    for number in range(min(threads, len(paths))):
        threading.Thread(target=work, daemon=True,
                         name=f"paskills-libraries-{number}").start()


try:
    _start_library_checks()
except BaseException:  # noqa: BLE001 - the app then starts as it always did
    pass
