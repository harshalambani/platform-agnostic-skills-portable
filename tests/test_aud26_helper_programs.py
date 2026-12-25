"""AUD-26: the build stops when Poppler or qpdf is missing, or when a helper
program is only a Git LFS placeholder. Made-up folders only."""
from __future__ import annotations

import inspect
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent

from bundling import build as pask_build  # noqa: E402

MARKER = b"version https://git-lfs.github.com/spec/v1\noid sha256:" + b"0" * 64 + b"\nsize 123456\n"


class _Log:
    def __init__(self):
        self.errs = []
        self.oks = []

    def err(self, m):
        self.errs.append(m)

    def ok(self, m):
        self.oks.append(m)

    def __getattr__(self, name):
        return lambda *a, **k: None


@pytest.fixture()
def proj(tmp_path, monkeypatch):
    root = tmp_path / "proj"
    (root / "vendor").mkdir(parents=True)
    monkeypatch.setattr(pask_build, "PROJECT_ROOT", root)
    monkeypatch.setattr(pask_build, "STAGING", tmp_path / "staging")
    return root


def _put(base: Path, rel: str, data: bytes = b"MZ-real") -> Path:
    p = base / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    return p


def _poppler(root, programs=("bin/pdftotext.exe", "bin/pdftoppm.exe")):
    for rel in programs:
        _put(root / "vendor" / "poppler", rel)
    _put(root / "vendor" / "poppler", "bin/some.dll")


def _staged(tool):
    return pask_build.STAGING / "App" / "PASkills" / tool


# ---- step 6 (Poppler) -------------------------------------------------------

def test_step6_exits_2_when_the_poppler_folder_is_missing(proj):
    log = _Log()
    with pytest.raises(SystemExit) as ei:
        pask_build.step6_poppler(log)
    assert ei.value.code == 2
    assert any("pdftotext.exe" in m for m in log.errs) and any("pdftoppm.exe" in m for m in log.errs)
    assert all(m.startswith("poppler bundle check FAILED: ") for m in log.errs)
    assert not log.oks


def test_step6_exits_2_when_the_poppler_folder_is_empty(proj):
    (proj / "vendor" / "poppler").mkdir()
    with pytest.raises(SystemExit) as ei:
        pask_build.step6_poppler(_Log())
    assert ei.value.code == 2


@pytest.mark.parametrize("have,missing", [("bin/pdftotext.exe", "pdftoppm.exe"),
                                          ("bin/pdftoppm.exe", "pdftotext.exe")])
def test_step6_exits_2_with_only_one_of_the_two_programs_and_names_the_other(proj, have, missing):
    _poppler(proj, programs=(have,))
    log = _Log()
    with pytest.raises(SystemExit) as ei:
        pask_build.step6_poppler(log)
    assert ei.value.code == 2
    assert len(log.errs) == 1 and missing in log.errs[0]
    assert "bundling\\refresh_binaries.py --target poppler" in log.errs[0]


def test_step6_exits_2_when_a_program_is_an_empty_file(proj):
    _poppler(proj)
    (proj / "vendor" / "poppler" / "bin" / "pdftoppm.exe").write_bytes(b"")
    with pytest.raises(SystemExit) as ei:
        pask_build.step6_poppler(_Log())
    assert ei.value.code == 2


def test_step6_passes_and_stages_both_programs_when_complete(proj):
    _poppler(proj)
    log = _Log()
    pask_build.step6_poppler(log)
    assert (_staged("poppler") / "bin" / "pdftotext.exe").is_file()
    assert (_staged("poppler") / "bin" / "pdftoppm.exe").is_file()
    assert not log.errs and log.oks


# ---- step 6b (qpdf) ---------------------------------------------------------

def test_step6b_exits_2_when_the_qpdf_folder_is_missing(proj):
    log = _Log()
    with pytest.raises(SystemExit) as ei:
        pask_build.step6b_qpdf(log)
    assert ei.value.code == 2
    assert any("qpdf.exe" in m and m.startswith("qpdf bundle check FAILED: ") for m in log.errs)


def test_step6b_exits_2_without_qpdf_exe(proj):
    _put(proj / "vendor" / "qpdf", "bin/qpdf29.dll")
    with pytest.raises(SystemExit) as ei:
        pask_build.step6b_qpdf(_Log())
    assert ei.value.code == 2


def test_step6b_passes_when_complete(proj):
    _put(proj / "vendor" / "qpdf", "bin/qpdf.exe")
    _put(proj / "vendor" / "qpdf", "bin/qpdf29.dll")
    log = _Log()
    pask_build.step6b_qpdf(log)
    assert (_staged("qpdf") / "bin" / "qpdf.exe").is_file()
    assert not log.errs


# ---- step 6c (placeholders) -------------------------------------------------

def _stage_all_real():
    for tool, rel in (("tesseract", "tesseract.exe"), ("poppler", "bin/pdftotext.exe"),
                      ("poppler", "bin/pdftoppm.exe"), ("qpdf", "bin/qpdf.exe")):
        _put(_staged(tool), rel)
    _put(_staged("tesseract"), "tessdata/eng.traineddata", b"x" * 50)


@pytest.mark.parametrize("tool,rel", [
    ("tesseract", "tesseract.exe"),
    ("poppler", "bin/pdftotext.exe"),
    ("qpdf", "bin/qpdf.exe"),
    ("qpdf", "bin/qpdf29.dll"),
    ("poppler", "share/poppler/deep/folder/data.bin"),
])
def test_step6c_exits_2_for_a_placeholder_in_each_folder(proj, tool, rel):
    _stage_all_real()
    _put(_staged(tool), rel, MARKER)
    log = _Log()
    with pytest.raises(SystemExit) as ei:
        pask_build.step6c_no_placeholders(log)
    assert ei.value.code == 2
    text = " ".join(log.errs)
    assert Path(rel).name in text and "(1 file(s) in all)" in text and "git lfs pull" in text
    assert not log.oks


def test_step6c_counts_every_placeholder_and_names_the_first(proj):
    _stage_all_real()
    _put(_staged("poppler"), "bin/pdftotext.exe", MARKER)
    _put(_staged("qpdf"), "bin/qpdf.exe", MARKER)
    _put(_staged("tesseract"), "tessdata/eng.traineddata", MARKER)
    log = _Log()
    with pytest.raises(SystemExit):
        pask_build.step6c_no_placeholders(log)
    text = " ".join(log.errs)
    assert "(3 file(s) in all)" in text and "eng.traineddata" in text


def test_step6c_passes_for_real_files_small_text_empty_and_marker_further_down(proj):
    _stage_all_real()
    _put(_staged("tesseract"), "tessdata/configs/tsv", b"tessedit_create_tsv 1\n")
    _put(_staged("tesseract"), "tessdata/empty.cfg", b"")
    _put(_staged("poppler"), "share/note.txt", b"some text\n" + MARKER)
    _put(_staged("qpdf"), "bin/readme.txt", b" " + MARKER)
    log = _Log()
    pask_build.step6c_no_placeholders(log)
    assert not log.errs and log.oks


def test_step6c_reads_only_the_first_bytes(proj, monkeypatch):
    _stage_all_real()
    sizes = []
    real_open = open

    def spy(path, mode="r", *a, **k):
        fh = real_open(path, mode, *a, **k)
        if "b" in mode and str(path).startswith(str(pask_build.STAGING)):
            real_read = fh.read

            class W:
                def __enter__(self_inner):
                    return self_inner

                def __exit__(self_inner, *e):
                    fh.close()

                def read(self_inner, n=-1):
                    sizes.append(n)
                    return real_read(n)
            return W()
        return fh

    monkeypatch.setattr("builtins.open", spy)
    pask_build.step6c_no_placeholders(_Log())
    assert sizes and all(0 < n <= 64 for n in sizes)


def test_step6c_is_fine_when_a_folder_is_not_there(proj):
    _put(_staged("qpdf"), "bin/qpdf.exe")
    pask_build.step6c_no_placeholders(_Log())


# ---- order in main() --------------------------------------------------------

def test_main_runs_5_6_6b_6c_in_this_order_before_step8():
    src = inspect.getsource(pask_build.main)
    order = [src.index("step5_native_binaries("), src.index("step6_poppler("),
             src.index("step6b_qpdf("), src.index("step6c_no_placeholders("),
             src.index("step8_render_inis(")]
    assert order == sorted(order)


# ---- the message of verify_tesseract_bundle ---------------------------------

def test_the_tesseract_message_has_no_carriage_return_and_the_whole_command(tmp_path):
    problems = pask_build.verify_tesseract_bundle(tmp_path / "nothing")
    text = " ".join(problems)
    assert "\r" not in text
    assert "bundling\\refresh_binaries.py" in text
