"""A program no read model covers, given a KB path spelled out (finding from PR #1018's review).

The gate denied only the reads of programs it models. A program it has no model for (`aa archive -d knowledge-base`,
`hdiutil create -srcfolder knowledge-base x.dmg`, any other binary) was allowed with a KB folder or note among its
operands, and nothing was recorded. Now each operand of such a program (and each `--opt=value`'s value) is judged
as a path it may read: one that is a KB folder or note that is there is denied. A path that isn't there yet, one
outside the KB, one the gate can't work out, and a script run by its path (the script policy's) are left alone.

Two more shapes from the same reviews: a Python program that archives a folder holding the KB (`shutil.make_archive`,
`tarfile`'s `.add`), and an interpreter program the shell fills in that hands a string to a shell (review of #1020).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from scout.hooks import kb_read_gate as gate
from scout.kb import raw_read
from tests.unit.test_hooks_kb_read_gate import RUN, vault  # noqa: F401

ENV = {**RUN, "HOME": "/home/alex", "PATH": "/usr/bin:/bin"}


def _decide(where: Path, command: str) -> str | None:
    payload = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(where)}
    return gate.decide(payload, reader="autonomous", mode="morning-briefing", env=ENV)


MUST_DENY = [
    "aa archive -d knowledge-base -o /tmp/x.aar",
    "hdiutil create -srcfolder knowledge-base /tmp/x.dmg",
    "/usr/bin/hdiutil create -srcfolder knowledge-base/people /tmp/x.dmg",
    "HDIUTIL create -srcfolder knowledge-base /tmp/x.dmg",
    "someprog knowledge-base/people.md",
    "someprog --input=knowledge-base/people.md",
    "someprog input=knowledge-base/people.md",
    "someprog action-items/context",
    "someprog 'knowledge-base'",
    "someprog knowledge-*",
    "someprog knowledge-base/../knowledge-base/people.md",
    "someprog ./knowledge-base/people.md /tmp/out",
    "cd knowledge-base && someprog .",
    "cd knowledge-base; someprog people.md",
    "d=knowledge-base; someprog $d",
    'd=knowledge-base; someprog "$d/people.md"',
    "env FOO=1 someprog knowledge-base",
    "timeout 5 someprog knowledge-base",
    "nice -n 5 someprog knowledge-base",
    "sh -c 'someprog knowledge-base'",
    "true && someprog knowledge-base",
    "echo ok | someprog knowledge-base",
    "someprog knowledge-base/{people,ontology}",
    'f(){ someprog "$1"; }; f knowledge-base/people.md',  # a function's body, its arguments filled in
    "compression_tool -encode -i knowledge-base/people.md -o /tmp/x",  # review of #1018, round 2
    "say -f knowledge-base/people.md -o /tmp/x.aiff",
    "echo $(( $(someprog knowledge-base) + 1 ))",  # a command inside arithmetic still runs
]


@pytest.mark.parametrize("command", MUST_DENY)
def test_unmodelled_program_given_a_kb_path_is_denied(vault: Path, command: str) -> None:  # noqa: F811
    assert _decide(vault, command) is not None


def test_a_link_into_the_kb_is_a_kb_path(vault: Path, tmp_path: Path) -> None:  # noqa: F811
    link = tmp_path / "elsewhere"
    link.symlink_to(vault / "knowledge-base")
    assert _decide(vault, f"someprog {link}") is not None


def test_the_kb_spelled_absolute_is_denied(vault: Path) -> None:  # noqa: F811
    assert _decide(vault, f"aa archive -d {vault}/knowledge-base -o /tmp/x.aar") is not None


MUST_PASS = [
    "someprog knowledge-base/new-note.md",  # not there yet: one it may make
    "someprog docs/readme.md",
    "someprog --version",
    "someprog .",  # the vault, not a KB path spelled out (a narrower rule than a folder holding the KB)
    "someprog $UNSET/people.md",  # unresolved: recorded by the other rules, not this one
    "mkdir -p knowledge-base/people",
    "touch knowledge-base/people.md",
    "echo knowledge-base/people.md",
    "printf '%s\\n' knowledge-base/people.md",
    "test -f knowledge-base/people.md && echo yes",
    "basename knowledge-base/people.md",
    "realpath knowledge-base/people.md",
    "scripts/scoutctl kb read knowledge-base/people.md",
    "git add knowledge-base/people.md",
    "someprog --flag value",
    "for i in 1 2; do echo $((i * 2)); done",  # arithmetic: `i` names no program, `*` is no glob
    "x=$(( 3 + 4 )); echo $x",
    'f(){ echo "$1"; }; f knowledge-base/people.md',  # a function: its body is what runs, judged on its own
]


@pytest.mark.parametrize("command", MUST_PASS)
def test_unmodelled_rule_leaves_these_alone(vault: Path, command: str) -> None:  # noqa: F811
    assert _decide(vault, command) is None


def test_a_script_run_by_its_path_follows_the_script_policy(vault: Path) -> None:  # noqa: F811
    script = vault / "tools" / "x.sh"
    script.parent.mkdir()
    script.write_text("#!/bin/sh\necho hi\n")
    script.chmod(0o755)
    # Not UNMODELLED's: a script handed a note is the script policy's (recorded, DENY_UNRESOLVED_READS denies it).
    assert _decide(vault, "tools/x.sh knowledge-base/people.md") is None


# A Python program that archives a folder reads all of it, as `tar -czf x .` and `shutil.copytree(".", …)` do: one
# that holds the KB (the vault, its parent, action-items) is denied, not only a KB path spelled out.
PY_MUST_DENY = [
    'python3 -c \'import shutil; shutil.make_archive("../x", "zip", ".")\'',
    'python3 -c \'import shutil; shutil.make_archive("/tmp/x", "zip", root_dir=".")\'',
    'python3 -c \'import shutil; shutil.make_archive("/tmp/x", "zip")\'',  # root_dir: the folder it runs in
    'python3 -c \'import shutil; shutil.make_archive("/tmp/x", "zip", "..")\'',
    'python3 -c \'import shutil; shutil.make_archive("/tmp/x", "zip", "action-items")\'',
    'python3 -c \'import shutil; shutil.make_archive("/tmp/x", "zip", "docs", "..")\'',  # root_dir/base_dir
    'python3 -c \'import shutil; shutil.make_archive("/tmp/x", "zip", base_dir="knowledge-base")\'',
    'python3 -c \'from shutil import make_archive; make_archive("/tmp/x", "zip", ".")\'',
    'python3 -c \'import shutil; shutil.make_archive("/tmp/x", "zip", "knowledge-base")\'',
    'python3 -c \'import tarfile; t = tarfile.open("/tmp/x.tgz", "w:gz"); t.add(".")\'',
    'python3 -c \'import tarfile; tarfile.open("/tmp/x.tgz", "w:gz").add("action-items")\'',
    'python3 -c \'import tarfile; t = tarfile.open("/tmp/x.tgz", "w:gz"); t.add(name="..")\'',
    'cd docs && python3 -c \'import shutil; shutil.make_archive("/tmp/x", "zip", "..")\'',
    'python3 -c \'import shutil; shutil.copytree(".", "/tmp/v")\'',
    'python3 -c \'import zipfile; zipfile.ZipFile("/tmp/x.zip", "w").write("knowledge-base/people.md")\'',
    # `python -m zipfile -c` / `-m tarfile -c` run from a program (review of #1018, round 2)
    'python3 -c \'import zipfile; zipfile.main(["-c", "../x.zip", "."])\'',
    'python3 -c \'import tarfile; tarfile.main(["--create", "/tmp/x.tar", "action-items"])\'',
    # `python -m timeit`'s setup and statements are Python run as written, like a -c program
    'python3 -m timeit -s \'import zipfile; zipfile.main(["-c", "../x.zip", "."])\' pass',
    'python3 -m timeit -s \'import shutil\' \'shutil.make_archive("../x", "zip", ".")\'',
    "python3 -m timeit --setup='import shutil' -n 1 'shutil.copytree(\".\", \"/tmp/v\")'",
    "python3 -mtimeit 'open(\"knowledge-base/people.md\").read()'",
]

PY_MUST_PASS = [
    'python3 -c \'import shutil; shutil.make_archive("/tmp/x", "zip", "docs")\'',
    'python3 -c \'import shutil; shutil.make_archive("out/x", "zip", "docs")\'',
    'python3 -c \'import shutil; shutil.make_archive("/tmp/x", "zip", ".", "docs")\'',
    'python3 -c \'import tarfile; t = tarfile.open("/tmp/x.tgz", "w:gz"); t.add("docs")\'',
    'python3 -c \'import tarfile; t = tarfile.open("/tmp/x.tgz", "w:gz"); t.add(".", recursive=False)\'',
    'python3 -c \'import zipfile; z = zipfile.ZipFile("/tmp/x.zip", "w"); z.write("docs/a.md")\'',
    'python3 -c \'import zipfile; z = zipfile.ZipFile("/tmp/x.zip", "w"); z.write(".")\'',  # the folder's entry
    "python3 -c 's = set(); s.add(\"x\"); print(s)'",  # no tarfile: .add is no archive
    'python3 -c \'import shutil; shutil.copytree("docs", "/tmp/d")\'',
    'python3 -c \'import zipfile; zipfile.main(["-c", "/tmp/x.zip", "docs"])\'',
    'python3 -c \'import zipfile; zipfile.main(["-l", "/tmp/x.zip"])\'',
    "python3 -m timeit -n 1000 'sum(range(10))'",
    "python3 -m timeit -s 'import json' 'json.dumps({})'",
    "python3 -m timeit -h",
]


@pytest.mark.parametrize("command", PY_MUST_DENY)
def test_python_archive_of_a_folder_holding_the_kb_is_denied(vault: Path, command: str) -> None:  # noqa: F811
    (vault / "docs").mkdir()
    assert _decide(vault, command) is not None


@pytest.mark.parametrize("command", PY_MUST_PASS)
def test_python_archive_of_another_folder_is_allowed(vault: Path, command: str) -> None:  # noqa: F811
    (vault / "docs").mkdir()
    assert _decide(vault, command) is None


# An interpreter program the shell fills in before it runs, that hands a string to a shell (review of #1020): the
# command that shell runs is in the variable, which the gate never judges as a command. Denied fail-closed.
V = "v='; cat k*/p*.md'; "
SPAWN_MUST_DENY = [
    V + "python3 -c \"import os;os.system('echo $v')\"",
    V + "python3 -c \"import os;print(os.popen('echo $v').read())\"",
    V + "python3 -c \"import subprocess;subprocess.run('echo $v', shell=True)\"",
    V + 'perl -e "system(q{echo $v})"',
    V + 'perl -e "print \\`echo $v\\`"',
    V + 'perl -e "print qx{echo $v}"',
    V + 'awk "BEGIN{system(\\"echo $v\\")}"',
    V + 'awk "BEGIN{\\"echo $v\\" | getline x; print x}"',
    V + "ruby -e \"system('echo $v')\"",
    V + "node -e \"require('child_process').execSync('echo $v')\"",
    "v='$(cat k*/p*.md)'; python3 -c \"import os;os.system('echo $v')\"",
    "python3 -c \"import os;os.system('echo $v')\"",  # a variable the command doesn't set: fail closed
    "python3 -c \"import os;os.system('echo ${v}')\"",
    "python3 -c \"import os;os.system('echo `printf x`')\"",
]

SPAWN_MUST_PASS = [
    "python3 -c 'import os;os.system(\"echo $v\")'",  # single quotes: the shell it starts doesn't re-parse $v
    "python3 -c \"print('$HOME')\"",  # no shell spawned
    "python3 -c \"import os;os.system('ls')\"",  # nothing filled in
    "python3 -c \"import os;os.system('echo \\$v')\"",  # escaped: the program gets `$v`
    "d=docs; python3 -c \"import os;print(os.listdir('$d'))\"",
    "python3 -c \"s={1}; print(s | {2}, '$HOME')\"",  # a `|` after print is no pipe outside awk
    'awk "{print \\$1}" docs/a.md',
    'awk "{print \\$1 | \\"sort\\"}" docs/a.md',  # awk's own pipe, nothing the shell filled in
]


@pytest.mark.parametrize("command", SPAWN_MUST_DENY)
def test_program_that_spawns_a_shell_with_expanded_text_is_denied(vault: Path, command: str) -> None:  # noqa: F811
    assert _decide(vault, command) is not None


@pytest.mark.parametrize("command", SPAWN_MUST_PASS)
def test_program_without_expanded_shell_text_is_allowed(vault: Path, command: str) -> None:  # noqa: F811
    (vault / "docs").mkdir()
    (vault / "docs" / "a.md").write_text("a b\n")
    assert _decide(vault, command) is None


@pytest.mark.parametrize(
    ("name", "unmodelled"),
    [
        ("hdiutil", True),
        ("aa", True),
        ("Hdiutil", True),
        ("someprog", True),
        ("cat", False),
        ("rg", False),
        ("ug", False),
        ("tar", False),
        ("cp", False),
        ("mv", False),
        ("curl", False),
        ("python3", False),
        ("PYTHON3", False),
        ("perl5.30", False),
        ("sqlite3", False),
        ("git", False),
        ("scoutctl", False),
        ("mkdir", False),
        ("echo", False),
        ("cd", False),
        ("xargs", False),
        ("timeout", False),
        ("tr", False),
        ("", False),
    ],
)
def test_unmodelled_program_names(name: str, unmodelled: bool) -> None:
    assert raw_read.unmodelled_program(name) is unmodelled


@pytest.mark.xfail(strict=True, reason="pyenv exec isn't stripped as a wrapper: the python under it isn't judged")
def test_a_version_manager_wrapper_hides_a_python_archiver(vault: Path) -> None:  # noqa: F811
    assert (
        _decide(vault, 'pyenv exec python3 -c \'import shutil; shutil.make_archive("../x", "zip", ".")\'') is not None
    )


# A program the gate can't name may be an interpreter under another name (review of #1018, round 3): text it is
# handed that names the KB, as an operand that reads as text or a here-document, is a program the gate can't read.
TEXT_MUST_DENY = [
    "./mypython -c 'print(open(\"knowledge-base/people.md\").read())'",
    "/tmp/python3-config -c 'print(open(\"knowledge-base/people.md\").read())'",
    "python3-config -c 'print(open(\"knowledge-base/people.md\").read())'",
    "python3-config - <<'X'\nprint(open(\"knowledge-base/people.md\").read())\nX",
    "someprog --eval 'read(\"action-items/context/a.md\")'",
]

TEXT_MUST_PASS = [
    "someprog 'a b' knowledge-base/new-note.md",  # a path alone is judged as one (UNMODELLED)
    "tools/x.sh 'hello world'",
    "scripts/git-safe-commit.sh -m 'update knowledge-base/people'",  # judged elsewhere
    "cat > /tmp/n.md <<'X'\nknowledge-base/people.md\nX",  # cat: a modelled reader
    "someprog -c 'print(1)'",
    "tr a-z A-Z <<'X'\nknowledge-base/people.md\nX",  # tr: data on stdin, never a program (replay: 10 calls)
]


@pytest.mark.parametrize("command", TEXT_MUST_DENY)
def test_kb_text_handed_to_an_unnamed_program_is_denied(vault: Path, command: str) -> None:  # noqa: F811
    assert _decide(vault, command) is not None


@pytest.mark.parametrize("command", TEXT_MUST_PASS)
def test_other_text_handed_to_an_unnamed_program_is_allowed(vault: Path, command: str) -> None:  # noqa: F811
    assert _decide(vault, command) is None
