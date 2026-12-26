"""The archive models K4 added (review of the agy runtime PR): macOS's xar, pkgbuild, productbuild, aa, hdiutil
and pkgutil, jar, and Python's ``-m zipfile``, ``-m tarfile``, ``-m zipapp`` and ``-m gzip`` (also as a package's
``__main__``, and behind runpy, cProfile, profile, pdb or trace), read as the archivers they are.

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
        # review round 1: a package's __main__, a module run by another (nested too), a python with a suffix
        ("python3", ["-m", "zipfile.__main__", "-c", "x.zip", "."], ("zipfile", ["-c", "x.zip", "."])),
        ("python3", ["-m", "runpy", "zipfile", "-c", "x.zip", "."], ("zipfile", ["-c", "x.zip", "."])),
        ("python3", ["-m", "runpy"], None),
        ("python3", ["-m", "cProfile", "-m", "zipfile", "-l", "x.zip"], ("zipfile", ["-l", "x.zip"])),
        ("python3", ["-m", "cProfile", "-s", "time", "-o", "p", "-m", "tarfile", "-t", "x"], ("tarfile", ["-t", "x"])),
        ("python3", ["-m", "cProfile", "--sort=time", "-m", "tarfile"], ("tarfile", [])),
        ("python3", ["-m", "cProfile", "-otime", "-m", "tarfile"], ("tarfile", [])),
        ("python3", ["-m", "cProfile", "--out", "p", "-m", "tarfile"], ("tarfile", [])),
        ("python3", ["-m", "cProfile", "x.py", "-m", "zipfile"], None),  # a script: its -m is the script's
        ("python3", ["-m", "cProfile", "-m"], None),
        ("python3", ["-m", "profile", "-m", "zipfile", "-c", "x.zip", "."], ("zipfile", ["-c", "x.zip", "."])),
        ("python3", ["-m", "pdb", "-c", "continue", "-m", "zipfile", "-l", "x"], ("zipfile", ["-l", "x"])),
        ("python3", ["-m", "trace", "--trace", "--module", "zipfile", "-l", "x"], ("zipfile", ["-l", "x"])),
        ("python3", ["-m", "trace", "-t", "--mod", "zipfile", "-l", "x"], ("zipfile", ["-l", "x"])),
        ("python3", ["-m", "trace", "-C", "d", "--ignore-dir=/x", "--module", "zipfile"], ("zipfile", [])),
        ("python3", ["-m", "trace", "-m", "zipfile"], None),  # trace's -m is --missing: zipfile is a script
        ("python3", ["-m", "runpy", "cProfile", "-m", "tarfile", "-t"], ("tarfile", ["-t"])),
        ("python3", ["-m", "runpy", "runpy", "zipfile.__main__", "-l", "x"], ("zipfile", ["-l", "x"])),
        ("python3-intel64", ["-m", "zipfile", "-l", "x"], ("zipfile", ["-l", "x"])),
        ("python3.11-intel64", ["-m", "tarfile", "-l", "x"], ("tarfile", ["-l", "x"])),
        ("aa", ["archive", "-d", "."], ("aa", ["archive", "-d", "."])),
        # review round 2: runners nested any depth, __main__ at every level, ipython, t and w names
        ("python3", ["-m", *["runpy"] * 9, "zipfile", "-l", "x"], ("zipfile", ["-l", "x"])),
        ("python3", ["-m", *["runpy"] * 8, "zipfile.__main__", "-l", "x"], ("zipfile", ["-l", "x"])),
        ("python3", ["-m", "runpy", "runpy.__main__", "zipfile", "-l", "x"], ("zipfile", ["-l", "x"])),
        ("python3", ["-m", *["runpy"] * 30], None),
        ("ipython", ["-m", "zipfile", "--", "-c", "x.zip", "."], ("zipfile", ["-c", "x.zip", "."])),
        ("ipython3", ["--m=tarfile", "--", "-l", "x"], ("tarfile", ["-l", "x"])),
        ("ipython", ["-m", "zipfile", "-l", "x"], ("zipfile", ["-l", "x"])),
        ("ipython", ["--", "-m", "zipfile"], None),
        ("ipython", ["-m", "json.tool"], None),
        ("python3.13t", ["-m", "zipfile", "-l", "x"], ("zipfile", ["-l", "x"])),
        ("pythonw", ["-m", "zipfile", "-l", "x"], ("zipfile", ["-l", "x"])),
        ("jar", ["cf", "x.jar", "."], ("jar", ["cf", "x.jar", "."])),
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
        # review round 1: a cluster ending in a letter that takes a value takes the next word
        ("zipapp", ["-co", "x.pyz", "."], ["."]),
        ("zipapp", ["-cm", "a:b", "-o", "x.pyz", "src"], ["src"]),
        ("zipapp", ["-ox.pyz", "src"], ["src"]),
        ("zipapp", ["-p", "/usr/bin/env python3", "-c", "src"], ["src"]),
        ("zipapp", ["--", "-src"], ["-src"]),
        ("aa", ["archive", "-d", ".", "-o", "x.aar"], ["."]),
        ("aa", ["archive", "-o", "x.aar"], ["."]),  # no -d: the folder it runs in
        ("aa", ["append", "-v", "-D", "knowledge-base", "-o", "x.aar"], ["knowledge-base"]),
        ("aa", ["archive", "-exclude-path", "-d", "-d", "docs"], ["docs"]),
        ("aa", ["manifest", "-d", "docs", "-o", "m"], ["docs"]),
        ("aa", ["extract", "-i", "x.aar", "-d", "out"], []),
        ("hdiutil", ["create", "-srcfolder", ".", "x.dmg"], ["."]),
        ("hdiutil", ["create", "-volname", "v", "-srcdir", "a", "-SRCFOLDER", "b", "x.dmg"], ["a", "b"]),
        ("hdiutil", ["create", "-size", "1g", "x.dmg"], []),
        ("hdiutil", ["makehybrid", "-o", "x.iso", "."], ["."]),
        ("hdiutil", ["makehybrid", "-iso", "-joliet", "-o", "x.iso", "src"], ["src"]),
        ("hdiutil", ["attach", "x.dmg"], []),
        ("pkgutil", ["--flatten", ".", "x.pkg"], ["."]),
        ("pkgutil", ["--flatten-full", "src", "x.pkg"], ["src"]),
        ("pkgutil", ["--expand", "x.pkg", "out"], []),
        ("jar", ["cf", "x.jar", "."], ["."]),
        ("jar", ["cvfm", "x.jar", "manifest.txt", "docs"], ["manifest.txt", "docs"]),
        ("jar", ["-cf", "x.jar", "-C", "kb", ".", "docs"], ["kb/.", "docs"]),
        ("jar", ["--create", "--file=x.jar", "--main-class", "a.B", "-C", "kb", "."], ["kb/."]),
        ("jar", ["--update", "--file", "x.jar", "--release", "9", "src"], ["src"]),
        ("jar", ["uf", "x.jar", "/abs"], ["/abs"]),
        ("jar", ["xf", "x.jar"], []),
        ("jar", ["--list", "--file", "x.jar"], []),
        ("jar", ["--cr", "--fi", "x.jar", "src"], ["src"]),
        ("aa", ["-v", "archive", "-d", "docs"], ["docs"]),
        ("aa", ["-v", "-v", "archive", "-o", "x.aar"], ["."]),
        ("aa", ["archive", "-src", "-d", "-D", "kb", "-o", "x"], ["kb"]),  # -src takes "-d"
        ("aa", ["archive", "-rename", "a", "b", "-d", "docs"], ["docs"]),
        ("aa", ["patch", "-src", "kb", "-dst", "o", "-i", "p.aar"], ["kb"]),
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
        ("aa", ["extract", "-i", "kb.aar", "-d", "out"], ["kb.aar"]),
        ("aa", ["list"], [_STDIN]),
        ("aa", ["archive", "-d", "."], []),
        ("pkgutil", ["--expand", "kb.pkg", "out"], ["kb.pkg"]),
        ("pkgutil", ["--flatten", ".", "x.pkg"], []),
        ("jar", ["xf", "kb.jar"], ["kb.jar"]),
        ("jar", ["tvf", "kb.jar"], ["kb.jar"]),
        ("jar", ["--extract", "--file=kb.jar"], ["kb.jar"]),
        ("jar", ["-x"], [_STDIN]),
        ("jar", ["cf", "x.jar", "."], []),
        ("jar", ["--ex", "--fi=kb.jar"], ["kb.jar"]),
        ("aa", ["-v", "extract", "-i", "kb.aar"], ["kb.aar"]),
        ("aa", ["patch", "-i", "kb.aar", "-d", "o"], ["kb.aar"]),
        ("hdiutil", ["attach", "kb.dmg", "-mountpoint", "/m"], ["kb.dmg"]),
        ("hdiutil", ["attach", "-mountpoint", "/m", "kb.dmg"], ["kb.dmg"]),
        ("hdiutil", ["convert", "-quiet", "kb.dmg", "-format", "UDTO", "-o", "x"], ["kb.dmg"]),
        ("hdiutil", ["convert", "-format", "UDZO", "a.dmg", "-o", "b.dmg"], ["a.dmg"]),
        ("hdiutil", ["checksum", "-Type", "SHA256", "x.dmg"], ["x.dmg"]),
        ("hdiutil", ["attach", "-nomount", "ram://2048"], []),
        ("hdiutil", ["attach", "-unknown", "v", "kb.dmg"], ["v", "kb.dmg"]),  # an unknown value over-reads
        ("hdiutil", ["udifderez", "kb.dmg"], ["kb.dmg"]),
        ("hdiutil", ["attach", "-encryption", "kb.dmg"], ["kb.dmg"]),
        ("hdiutil", ["attach", "-encryption", "AES-128", "kb.dmg"], ["kb.dmg"]),
        ("hdiutil", ["attach", "file:///v/k%20b.dmg"], ["/v/k b.dmg"]),
        ("hdiutil", ["attach", "FILE://localhost/v/kb.dmg"], ["/v/kb.dmg"]),
        ("hdiutil", ["imageinfo", "file://kb.dmg"], ["kb.dmg"]),
        ("hdiutil", ["attach", "http://h/x.dmg", "https://h/y.dmg"], []),
        ("hdiutil", ["attach", "ftp://h/x.dmg"], ["ftp://h/x.dmg"]),
        ("hdiutil", ["burn", "kb.dmg"], ["kb.dmg"]),
        ("hdiutil", ["makehybrid", "-o", "x.iso", "kb.dmg"], ["kb.dmg"]),
        ("hdiutil", ["makehybrid", "-o", "x.iso", "docs"], ["docs"]),  # the judge leaves a folder to _archive_inputs
        ("hdiutil", ["makehybrid", "-o", "x.iso", "kb.dat"], ["kb.dat"]),  # an image whatever its name
        ("hdiutil", ["makehybrid", "-hfs-volume-name", "MyDisk", "-o", "x.iso", "docs"], ["docs"]),
        ("hdiutil", ["makehybrid", "-copyright-file", "c.txt", "-o", "x.iso", "docs"], ["docs"]),  # packed, no image
        ("hdiutil", ["attach", "-application", "kb.dmg"], ["kb.dmg"]),  # makehybrid's options are only its own
        # K4, review round 5: hdiutil ignores a file:// URL's host, drops its fragment and stops at a NUL; a URL the
        # shell may fill in or glob is placed nowhere (None).
        ("hdiutil", ["attach", "file://foo/v/kb.dmg"], ["/v/kb.dmg"]),
        ("hdiutil", ["attach", "file://127.0.0.1/v/kb.dmg"], ["/v/kb.dmg"]),
        ("hdiutil", ["attach", "file://LOCALHOST/v/kb.dmg"], ["/v/kb.dmg"]),
        ("hdiutil", ["attach", "file://%4COCALHOST/v/kb.dmg"], ["/v/kb.dmg"]),
        ("hdiutil", ["attach", "file:///v/kb.dmg#/../../tmp/x"], ["/v/kb.dmg"]),
        ("hdiutil", ["attach", "file:///v/kb.dmg%00/../../tmp/x"], ["/v/kb.dmg"]),
        ("hdiutil", ["attach", "file:////v/kb.dmg"], ["/v/kb.dmg"]),
        ("hdiutil", ["attach", "file:///v/kb.dmg?/../../tmp/x"], [None]),
        ("hdiutil", ["attach", "file://x$V/kb.dmg"], [None]),
        ("hdiutil", ["attach", "file:///$V/kb.dmg"], [None]),
        ("hdiutil", ["attach", "file:/v/kb.dmg"], ["file:/v/kb.dmg"]),  # one slash: a relative name to hdiutil
        ("hdiutil", ["create", "-srcfolder", ".", "x.dmg"], []),
        ("zipsplit", ["-n", "1000", "-b", "out", "kb.zip"], ["kb.zip"]),
        ("zipcloak", ["-O", "out.zip", "kb.zip"], ["kb.zip"]),
        ("zipcloak", [], [_STDIN]),
    ],
)
def test_which_archive_each_reads(name: str, args: list[str], reads: list[str | None]) -> None:
    assert _archive_reads(name, args) == reads


def test_python_zipfile_follows_links_and_tarfile_stores_them() -> None:
    assert _archive_follows("zipfile", ["-c", "x.zip", "."])
    assert _archive_follows("zipapp", ["."])
    assert not _archive_follows("tarfile", ["-c", "x.tar", "."])
    assert not _archive_follows("xar", ["-cf", "x.xar", "."])
    assert _archive_follows("jar", ["cf", "x.jar", "."])
