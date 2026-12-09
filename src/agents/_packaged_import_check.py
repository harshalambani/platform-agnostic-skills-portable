"""Import every skill's modules and report any that fail (YE-03).

Why this file exists
--------------------
The packaged app ships ``agents/`` as raw ``.py`` files, outside PyInstaller's
dependency analysis. A module that only an agent imports can be missing from
the bundle, and the failure shows up only when the user runs that skill.
``bundling/build.py`` runs this file with the freshly built ``pa_skills.exe``
(``pa_skills.exe <this file>``; the exe runs it through its script dispatch)
so a missing module fails the build instead.

It only imports. It never calls a skill's ``run()``.

Output: one ``FAIL <skill>: <module>: <error>`` line per failure, then a
summary line. Exit code 0 when every import works, 1 when any fails, 2 when no
skill was found at all (an empty check must not pass).

Run by hand in a source checkout (``src`` must be importable, as it is from
``src/`` itself or with ``PYTHONPATH=src``)::

    cd src
    python agents/_packaged_import_check.py
"""
from __future__ import annotations

import importlib
import sys
from pathlib import Path


def skill_modules(agents_root: Path, package: str = "agents") -> list[tuple[str, str]]:
    """``(skill folder, dotted module)`` for every skill's entry-point module
    (the registry loads the check function from the same module), read from
    each ``skill.yaml``."""
    import yaml  # bundled: agents/yaml_cache.py needs it too

    out: list[tuple[str, str]] = []
    for skill_dir in sorted(Path(agents_root).iterdir()):
        manifest = skill_dir / "skill.yaml"
        if not manifest.is_file():
            continue
        data = yaml.safe_load(manifest.read_text(encoding="utf-8")) or {}
        entry = str(data.get("entry_point") or "")
        modules: list[str] = []
        if ":" in entry:
            modules.append(entry.split(":", 1)[0])
        if not modules:
            modules.append("agent")  # a skill.yaml without an entry point
        for mod in dict.fromkeys(modules):
            out.append((skill_dir.name, f"{package}.{skill_dir.name}.{mod}"))
    return out


def run_check(agents_root: Path, package: str = "agents") -> tuple[int, list[str]]:
    """Import every skill module. Returns ``(exit code, report lines)``."""
    lines: list[str] = []
    pairs = skill_modules(agents_root, package)
    if not pairs:
        return 2, [f"FAIL no skill.yaml found under {agents_root}"]
    failed = 0
    for skill, module in pairs:
        try:
            importlib.import_module(module)
        except BaseException as exc:  # noqa: BLE001 - SystemExit on import counts too
            if isinstance(exc, KeyboardInterrupt):
                raise
            failed += 1
            lines.append(f"FAIL {skill}: {module}: {type(exc).__name__}: {exc}")
    lines.append(f"import check: {len(pairs) - failed} of {len(pairs)} skill modules imported, "
                 f"{failed} failed")
    return (1 if failed else 0), lines


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    root = Path(__file__).resolve().parent
    package = "agents"
    if args:  # tests point this at a synthetic tree: <root> [package]
        root = Path(args[0]).resolve()
        package = args[1] if len(args) > 1 else root.name
    code, lines = run_check(root, package)
    for line in lines:
        print(line)
    sys.stdout.flush()
    return code


if __name__ == "__main__":
    sys.exit(main())
