"""The archive models K4 added (review of the agy runtime PR): macOS's xar, pkgbuild and productbuild, and Python's
``-m zipfile``, ``-m tarfile``, ``-m zipapp`` and ``-m gzip``, read as the archivers they are.

What each archives (judged as a recursive read's roots) and which archive it reads members of; the gate-level
must-deny and must-pass cases are in test_kb_read_gate_zsh_words.py and test_kb_read_gate_other_readers.py.
"""

from __future__ import annotations

import pytest

from scout.kb.raw_read import _STDIN, _archive_follows, _archive_inputs, _archive_reads, archive_tool


@pytest.mark.parametrize(
    ("name", "args", "tool"),
    [
        ("tar", ["cf", "x.tar", "."], ("tar", ["cf", "x.tar", "."])),
        ("xar", ["-cf", "x.xar", "."], ("xar", ["-cf", "x.xar", "."])),
        ("python3", ["-m", "zipfile", "-c", "x.zip", "."], ("zipfile", ["-c", "x.zip", "."])),
        ("python3.12", ["-I", "-mtarfile", "-l", "kb.tgz"], ("tarfile", ["-l", "kb.tgz"])),
        ("pypy3", ["-m", "zipapp", "src"], ("zipapp", ["src"])),
        ("python3", ["-m", "'zipfile'", "-l", "'kb.zip'"], ("zipfile", ["-l", "kb.zip"])),
        ("python3", ["-m", "gzip", "--dec", "kb.gz"], ("gzip", ["-d", "kb.gz"])),
        ("python3", ["-m", "gzip", "--best", "x.log"], ("gzip", ["--best", "x.log"])),
        ("python3", ["-m", "http.server"], None),
        ("python3", ["-c", "import zipfile"], None),
        ("python3", ["script.py", "-m", "zipfile"], None),
        ("node", ["-m", "zipfile"], None),
    ],
)
def test_archive_tool_names_the_tool_a_command_runs(name: str, args: list[str], tool: object) -> None:
    assert archive_tool(name, args) == tool


@pytest.mark.parametrize(
    ("name", "args", "inputs"),
    [
        ("xar", ["-cf", "x.xar", "--compression=none", "."], ["."]),
        ("xar", ["--compression", "none", "-c", "-f", "x.xar", "docs", "scripts"], ["docs", "scripts"]),
        ("xar", ["-cvfx.xar", "--exclude", "re", "--", "-odd"], ["-odd"]),
        ("xar", ["-xf", "x.xar", "-C", "out"], []),
        ("pkgbuild", ["--root", ".", "--identifier", "x", "--version", "1", "x.pkg"], ["."]),
        ("pkgbuild", ["--root=docs", "--scripts", "s", "x.pkg"], ["docs", "s"]),
        ("pkgbuild", ["--identifier", "x", "--root"], []),  # no value: nothing packed
        ("productbuild", ["--root", ".", "/", "x.pkg"], ["."]),
        ("productbuild", ["--distribution", "d.dist", "--resources", "r", "--package-path", "p", "x.pkg"], ["r", "p"]),
        ("zipfile", ["-c", "x.zip", ".", "docs"], [".", "docs"]),
        ("zipfile", ["-cx.zip", "."], ["."]),
        ("zipfile", ["--create=x.zip", "docs"], ["docs"]),
        ("zipfile", ["--metadata-encoding", "cp437", "-l", "x.zip"], []),
        ("tarfile", ["-vc", "x.tar", "."], ["."]),
        ("tarfile", ["--cre", "x.tar", "--", "-odd"], ["-odd"]),
        ("tarfile", ["--filter=data", "-e", "kb.tgz", "out"], []),
        ("tarfile", ["--filter", "data", "--verbose", "-c", "x.tar", "docs"], ["docs"]),
        ("zipapp", [".", "-m", "a:b", "-o", "x.pyz"], ["."]),
        ("zipapp", ["--output=x.pyz", "--main", "a:b", "-c", "src"], ["src"]),
        ("zipapp", ["--out", "x.pyz", "src"], ["src"]),
        ("zipapp", ["x.pyz", "--info"], []),
        ("zipapp", ["--inf", "x.pyz"], []),
    ],
)
def test_what_each_archives(name: str, args: list[str], inputs: list[str]) -> None:
    assert _archive_inputs(name, args) == (inputs, False)


@pytest.mark.parametrize(
    ("name", "args", "reads"),
    [
        ("xar", ["-xf", "kb.xar"], ["kb.xar"]),
        ("xar", ["-t", "-f", "kb.xar"], ["kb.xar"]),
        ("xar", ["--dump-toc=-", "-f", "kb.xar"], ["kb.xar"]),
        ("xar", ["-x"], [_STDIN]),
        ("xar", ["-cf", "x.xar", "."], []),
        ("pkgbuild", ["--root", ".", "x.pkg"], []),
        ("zipfile", ["-e", "kb.zip", "out"], ["kb.zip"]),
        ("zipfile", ["--list", "kb.zip"], ["kb.zip"]),
        ("zipfile", ["--test=kb.zip"], ["kb.zip"]),
        ("zipfile", ["-c", "x.zip", "."], []),
        ("zipfile", [], []),
        ("tarfile", ["-t"], [_STDIN]),
        ("tarfile", ["-l", "kb.tgz"], ["kb.tgz"]),
        ("zipapp", ["old.pyz", "-o", "new.pyz"], ["old.pyz"]),
        ("zipapp", ["kb.zip", "-o", "new.pyz"], ["kb.zip"]),
        ("zipapp", ["src", "-o", "new.pyz"], []),
        ("zipapp", ["--info", "x.pyz"], []),
    ],
)
def test_which_archive_each_reads(name: str, args: list[str], reads: list[str | None]) -> None:
    assert _archive_reads(name, args) == reads


def test_python_zipfile_follows_links_and_tarfile_stores_them() -> None:
    assert _archive_follows("zipfile", ["-c", "x.zip", "."])
    assert _archive_follows("zipapp", ["."])
    assert not _archive_follows("tarfile", ["-c", "x.tar", "."])
    assert not _archive_follows("xar", ["-cf", "x.xar", "."])
