"""A program no read model covers, given a KB path spelled out (finding from PR #1018's review).

The gate denied only the reads of programs it models. A program it has no model for (`aa archive -d knowledge-base`,
`hdiutil create -srcfolder knowledge-base x.dmg`, any other binary) was allowed with a KB folder or note among its
operands, and nothing was recorded. Now each operand of such a program (and each `--opt=value`'s value) is judged
as a path it may read: one that is a KB folder or note that is there is denied. A path that isn't there yet, one
outside the KB, one the gate can't work out, and a script run by its path (the script policy's) are left alone.

Two more shapes from the same reviews: a Python program that archives a folder holding the KB (`shutil.make_archive`,
`tarfile`'s `.add`), and an interpreter program the shell fills in (review of #1020).

Round 2 (review of #1027): the paths an operand spells inside it (`-iFILE`, `@FILE`, `file://`, `src:dst`, `a,b`),
a binary run by its path, a prefix assignment's path, Python's aliases for the archive calls, any expansion in an
interpreter's program (not only one beside a shell-spawning call), and the cost of judging thousands of operands.

Round 3 (review of #1027, round 2): an operand's spaces and percent-encoding, a KB path inside any option's code,
startup files (`ENV=… sh -i`, `export BASH_ENV=…`), and what the shell fills into an interpreter's program: put in
when the gate can vouch for it, so the read models judge the program that runs, else denied.
"""

from __future__ import annotations

import time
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
    # round 2: a path an operand spells inside it, past an option letter, an `@`, a URL scheme, `=`, `,` or `:`
    "someprog -includeknowledge-base/people.md",
    "someprog -iknowledge-base/people.md",
    "clang @knowledge-base/people.md",
    "xmllint file://$PWD/knowledge-base/people.md",
    'docker run -v "$PWD/knowledge-base:/kb" img',
    "docker run --mount type=bind,source=./knowledge-base,target=/kb img",
    "someprog --in=a,knowledge-base/people.md",
    "someprog a=b=knowledge-base/people.md",
    "someprog {1..3} knowledge-base/people.md",
    "/opt/nowhere/bin/m4 knowledge-base/people.md",  # a binary by its path that isn't a script: judged by name
    "BASH_ENV=knowledge-base/people.md bash -c true",  # a prefix assignment's path
    "ENV=knowledge-base/people.md sh -c true",
    "trash knowledge-base/people.md",  # moves it out of the vault
    "date -f knowledge-base/people.md",  # GNU date reads the dates in it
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
    "someprog {1..100000}",  # too many words to spell out: judged as the glob that covers them
    "date +%F",
    'docker run -v "$PWD/docs:/d" img',
    "someprog docs knowledge-base-tools",
    "FOO=docs/a.md someprog",
]


@pytest.mark.parametrize("command", MUST_PASS)
def test_unmodelled_rule_leaves_these_alone(vault: Path, command: str) -> None:  # noqa: F811
    assert _decide(vault, command) is None


def test_a_binary_run_by_its_path_is_judged_by_name(vault: Path, tmp_path: Path) -> None:  # noqa: F811
    tool = tmp_path / "bin" / "m4"
    tool.parent.mkdir()
    tool.write_bytes(b"\xcf\xfa\xed\xfe" + bytes(64))  # a Mach-O header: no script the script policy reads
    tool.chmod(0o755)
    assert _decide(vault, f"{tool} knowledge-base/people.md") is not None
    assert _decide(vault, f"{tool} docs/a.md") is None


# Fail-closed cost: judging every operand of an unmodelled program lists no folder for one that names no KB folder.
def test_thousands_of_operands_are_judged_quickly(vault: Path, tmp_path: Path) -> None:  # noqa: F811
    env = {**ENV, "HOME": str(tmp_path / "home")}
    words = " ".join(f"docs/f{i}.md" for i in range(2000))

    def took(command: str) -> float:
        payload = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(vault)}
        start = time.perf_counter()
        assert gate.decide(payload, reader="autonomous", mode="morning-briefing", env=env) is None
        return time.perf_counter() - start

    took("echo warm")
    base = took(f"echo {words}")  # a program known to read nothing: no operand judged
    judged = took(f"someprog {words}")
    assert judged < 4 * base + 1.0, (judged, base)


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
    # round 2: the same calls under other names, and the folder spelled as Python's
    'python3 -c \'import os, shutil; shutil.make_archive("../x", "zip", os.curdir)\'',
    'python3 -c \'import os, shutil; shutil.make_archive("../x", "zip", os.getcwd())\'',
    'python3 -c \'import shutil as s; s.make_archive("../x", "zip", ".")\'',
    'python3 -c \'from shutil import make_archive as m; m("../x", "zip", ".")\'',
    'python3 -c \'__import__("shutil").make_archive("../x", "zip", ".")\'',
    'python3 -c \'import shutil as s; s.copytree(".", "/tmp/k")\'',
    'python3 -c \'import tarfile as tf; t = tf.open("/tmp/x.tgz", "w:gz"); t.add(".")\'',
    'python3 -c \'import tarfile\nwith tarfile.open("/tmp/x.tgz", "w:gz") as t:\n    t.add(".")\'',
    'python3 -c \'import tarfile\ndef pack(t):\n    t.add(".")\npack(tarfile.open("/tmp/x.tgz", "w"))\'',
    'python3 -m cProfile -m timeit -s \'import shutil\' \'shutil.make_archive("../x", "zip", ".")\'',
    "python3 -m code <<'X'\nopen('knowledge-base/people.md').read()\nX",
    "python3 -m asyncio <<'X'\nopen('knowledge-base/people.md').read()\nX",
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
    "python3 -c 'import tarfile; seen = set(); seen.add(\".\"); print(seen)'",  # a set's .add, beside tarfile
    "python3 -m cProfile -m timeit -s 'import os' 'os.getpid()'",
]


@pytest.mark.parametrize("command", PY_MUST_DENY)
def test_python_archive_of_a_folder_holding_the_kb_is_denied(vault: Path, command: str) -> None:  # noqa: F811
    (vault / "docs").mkdir()
    assert _decide(vault, command) is not None


@pytest.mark.parametrize("command", PY_MUST_PASS)
def test_python_archive_of_another_folder_is_allowed(vault: Path, command: str) -> None:  # noqa: F811
    (vault / "docs").mkdir()
    assert _decide(vault, command) is None


# An interpreter program the shell fills in before it runs (review of #1020; widened in round 2): what the value
# holds becomes part of the program, which the gate never judges. Denied fail-closed, unless the value can't change
# a program (`$HOME`, `$PWD`, a variable set only to plain path characters), or the program is in single quotes.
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
    # round 2: no shell-spawning call needed, and any spawning API
    "v=\"');import os;os.system('cat k*/p*.md');('\"; python3 -c \"print('$v')\"",
    "python3 -c \"print('$(cat f)')\"",
    "read v < f; python3 -c \"print('$v')\"",
    "perl -e \"print '$v'\"",
    'awk "BEGIN{print \\"$v\\"}"',
    "node -e \"console.log('$v')\"",
    "python3 - <<EOF\nprint('$v')\nEOF",
    "python3 -c 'a\\'\"$v\"'b'",  # a backslash at the end of single quotes escapes nothing after them
    "python3 -c \"import os; os.posix_spawn('/bin/sh', ['sh', '-c', '$v'], {})\"",
    'perl -e "open(F, q{echo $v |}); print <F>"',
    "ruby -e \"print open('|echo $v').read\"",
    "python3 -c \"import os; getattr(os, 'sys' + 'tem')('$v')\"",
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
    # round 2: list-form exec with values that can't change the program
    "python3 -c \"import subprocess; subprocess.run(['ls', '$HOME'])\"",
    "f=docs/a.md; python3 -c \"import subprocess; subprocess.run(['wc', '-l', '$f'])\"",
    "node -e \"require('child_process').execFileSync('git', ['-C', '$PWD', 'status'])\"",
    "python3 - <<'EOF'\nprint('$v')\nEOF",  # a quoted here-document: the program gets `$v`
    "awk -v x=1 '{print $1}' docs/a.md",
]


@pytest.mark.parametrize("command", SPAWN_MUST_DENY)
def test_interpreter_program_the_shell_fills_in_is_denied(vault: Path, command: str) -> None:  # noqa: F811
    assert _decide(vault, command) is not None


@pytest.mark.parametrize("command", SPAWN_MUST_PASS)
def test_interpreter_program_the_shell_cannot_change_is_allowed(vault: Path, command: str) -> None:  # noqa: F811
    (vault / "docs").mkdir()
    (vault / "docs" / "a.md").write_text("a b\n")
    assert _decide(vault, command) is None


@pytest.mark.parametrize(
    ("name", "unmodelled"),
    [
        ("hdiutil", False),  # modelled since #1018
        ("aa", False),
        ("Hdiutil", False),
        ("mkbom", True),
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
        ("trash", True),
        ("date", True),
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


# A program the gate can't name may be an interpreter under another name (review of #1018, round 3): a program it is
# handed that names the KB (an option that takes code, or a here-document it reads as its program) is one the gate
# can't read. Text that only names the KB is no program (round 2).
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
    "someprog docs/a.md <<'X'\nknowledge-base/people.md\nX",  # an operand: stdin is data, not its program
]

# Text naming the KB handed to a program that runs no code (round 2), from a folder where the words aren't KB paths.
FD_MUST_PASS = [
    "npm test -- --grep 'knowledge-base'",
    "terminal-notifier -message 'Updated knowledge-base/people.md'",
    "someprog -m 'fix (knowledge-base)'",
    "pytest -k 'knowledge_base'",
    "someprog --name 'knowledge-base notes'",
]


@pytest.mark.parametrize("command", TEXT_MUST_DENY)
def test_kb_text_handed_to_an_unnamed_program_is_denied(vault: Path, command: str) -> None:  # noqa: F811
    assert _decide(vault, command) is not None


@pytest.mark.parametrize("command", TEXT_MUST_PASS)
def test_other_text_handed_to_an_unnamed_program_is_allowed(vault: Path, command: str) -> None:  # noqa: F811
    assert _decide(vault, command) is None


@pytest.mark.parametrize("command", FD_MUST_PASS)
def test_kb_text_that_is_no_program_is_allowed(vault: Path, command: str) -> None:  # noqa: F811
    (vault / "docs").mkdir()
    assert _decide(vault / "docs", command) is None


# Round 3 (review of #1027, round 2): an operand with whitespace in it is a path too when it names the KB in one
# (a note's name may have spaces; surrounding spaces don't hide it), a percent-encoded `file:` URL, a path inside
# an option's code whatever the flag, and a startup file a prefix or an export hands a shell.
SPACED_MUST_DENY = [
    'someprog --input="knowledge-base/my note.md"',
    'someprog -i"knowledge-base/my note.md"',
    'someprog @"knowledge-base/my note.md"',
    'someprog "knowledge-base/people.md "',
    'someprog " knowledge-base/people.md"',
    'someprog "knowledge-base/people.md,docs/a b.md"',
    "NODE_OPTIONS='--require ./knowledge-base/people.md' node -e 1",
    'xmllint "file://$PWD/knowledge%2Dbase/people%2Emd"',
    "lldb --batch -o 'platform shell cat knowledge-base/people.md'",
    "gdb -batch -ex 'shell cat knowledge-base/people.md'",
    "watch -n1 'cat knowledge-base/people.md'",
    "clickhouse local -q \"select * from file('knowledge-base/people.md')\"",
    "someprog --query \"select * from file('knowledge-base/my note.md')\"",
    "ENV=knowledge-base/people.md sh -i </dev/null",
    "env ENV=knowledge-base/people.md sh -i",
    "export BASH_ENV=knowledge-base/people.md; bash -c true",
    './mypython -c \'import shutil; shutil.make_archive("x", "zip", "knowledge-base")\'',
    'mkdir -p "docs/a b" && cd "docs/a b" && someprog "$PWD/../../knowledge-base/people.md"',
]

# Text that mentions the KB in no path, and a program that only looks at a file's time.
SPACED_MUST_PASS = [
    "someprog -m 'fix knowledge-base typo'",
    "someprog --title='see knowledge-base docs'",
    "someprog --grep 'knowledge-base notes'",
    'someprog "docs/a b.md"',
    "date -r knowledge-base/people.md",
    "NOTE=knowledge-base/people.md; echo done",  # a variable set alone: no program handed it
]


@pytest.mark.parametrize("command", SPACED_MUST_DENY)
def test_a_kb_path_with_whitespace_or_encoding_is_denied(vault: Path, command: str) -> None:  # noqa: F811
    (vault / "knowledge-base" / "my note.md").write_text("# N\n")
    assert _decide(vault, command) is not None


@pytest.mark.parametrize("command", SPACED_MUST_PASS)
def test_text_that_names_the_kb_in_no_path_is_allowed(vault: Path, command: str) -> None:  # noqa: F811
    assert _decide(vault, command) is None


# An interpreter's program the shell fills in (round 3): the gate puts in what it can vouch for (a value the command
# sets once, plainly, of `[A-Za-z0-9_./-]`; $PWD and $HOME as it reads them; USER, LOGNAME, TMPDIR, SHELL from the
# environment) and judges the program that makes. Any other expansion, in the program's words, a here-document, a
# here-string or text piped into it, denies it.
BUILT_MUST_DENY = [
    "d=\"x');print(open('know'+'ledge-base/people.md'))('\"; mkdir -p \"docs/$d\" && cd \"docs/$d\" && "
    "python3 -c \"print('$PWD')\"",
    "f=system; python3 -c \"import os; os.$f('cat k*/p*.md')\"",
    "m=shutil; python3 -c \"import $m; $m.make_archive('x','zip','.')\"",
    "f=system; python3 - <<EOF\nimport os; os.$f('cat k*/p*.md')\nEOF",
    'f=system; perl -e "$f(q{cat k*/p*.md})"',
    "v=docs; v+=x; python3 -c \"print('$v')\"",
    "v=docs; : ${v:=x}; python3 -c \"print('$v')\"",
    "v=docs; IFS= read v; python3 -c \"print('$v')\"",
    "v=docs; select v in a b; do break; done; python3 -c \"print('$v')\"",
    "v=docs; v[0]=x; python3 -c \"print('$v')\"",
    "v=docs; source x.sh; python3 -c \"print('$v')\"",
    "v=docs; . ./x.sh; python3 -c \"print('$v')\"",
    "v=docs; trap 'v=x' DEBUG; python3 -c \"print('$v')\"",
    "v=docs; declare -n r=v; python3 -c \"print('$v')\"",
    "v=docs; print -v v x; python3 -c \"print('$v')\"",
    "v=docs; set -A v x; python3 -c \"print('$v')\"",
    "v=docs; getopts a v; python3 -c \"print('$v')\"",
    "v=docs; let v=1; python3 -c \"print('$v')\"",
    "v=docs; ((v=1)); python3 -c \"print('$v')\"",
    "v=docs; exec {v}>/dev/null; python3 -c \"print('$v')\"",
    "v=docs; eval 'v=x'; python3 -c \"print('$v')\"",
    "v=docs; unset v; python3 -c \"print('$v')\"",
    "v=docs; if true; then v=x; else v=docs; fi; python3 -c \"print('$v')\"",
    'v=docs; printf -v "$n" x; python3 -c "print(\'$v\')"',
    "v=\"');import os;os.system('cat k*');('\"; python3 - <<< \"print('$v')\"",
    "v=\"');import os;os.system('cat k*');('\"; python3 <<< \"print('$v')\"",
    "v=\"');import os;os.system('cat k*');('\"; echo \"print('$v')\" | python3",
    "v=\"');import os;os.system('cat k*');('\"; printf '%s' \"print('$v')\" | python3 -",
    "python3 -c \"print('$OLDPWD')\"",
    "python3 -c \"print('$1')\"",
]

BUILT_MUST_PASS = [
    "python3 -c \"print('$PWD')\"",
    "python3 -c \"print('$USER')\"",
    "python3 -c \"print('$TMPDIR')\"",
    "v=docs; python3 - <<< \"print('$v')\"",
    "v=docs; echo \"print('$v')\" | python3",
    "for f in a.md b.md; do python3 -c \"print('$f')\"; done",
    "d=docs; python3 - <<EOF\nimport os\nd = '$d'\nprint(os.listdir(d))\nEOF",
    "python3 -c 'print(\"$v\")'",
]


@pytest.mark.parametrize("command", BUILT_MUST_DENY)
def test_a_program_the_gate_cannot_fill_in_is_denied(vault: Path, command: str) -> None:  # noqa: F811
    assert _decide(vault, command) is not None


@pytest.mark.parametrize("command", BUILT_MUST_PASS)
def test_a_program_the_gate_fills_in_is_judged_as_it_runs(
    vault: Path,  # noqa: F811
    command: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("USER", "alex")
    monkeypatch.setenv("TMPDIR", "/var/folders/ab/T/")
    (vault / "docs").mkdir()
    assert _decide(vault, command) is None


def test_an_environment_value_that_could_change_the_program_denies(
    vault: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("USER", "a');import os;os.system('cat k*');('")
    assert _decide(vault, "python3 -c \"print('$USER')\"") is not None


# Fail-closed cost: a path that isn't there lists no folder (round 3: thousands of new notes in a big folder).
def test_thousands_of_new_paths_are_judged_quickly(vault: Path, tmp_path: Path) -> None:  # noqa: F811
    env = {**ENV, "HOME": str(tmp_path / "home")}
    people = vault / "knowledge-base" / "people"
    people.mkdir(exist_ok=True)
    for i in range(3000):
        (people / f"p{i}.md").write_text("# P\n")
    words = " ".join(f"knowledge-base/people/new{i}.md" for i in range(1000))

    def took(command: str) -> float:
        payload = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(vault)}
        start = time.perf_counter()
        assert gate.decide(payload, reader="autonomous", mode="morning-briefing", env=env) is None
        return time.perf_counter() - start

    took("echo warm")
    base = took(f"echo {words}")
    judged = took(f"someprog {words}")
    assert judged < 3 * base + 1.0, (judged, base)


# Round 4 (review of #1027, round 3). A: a default-assign expansion sets its name, quoted or subscripted. B: $PWD
# after a `cd` the gate doesn't follow, or one that resolves links. C: option text that names the KB folder as a word
# (not a message option's): each word is judged, so the KB folder there denies. Words that name the KB folder itself
# are denied from where it is (the corpus has none from unmodelled programs).
R4_MUST_DENY = [
    "v=; : \"${v:=');import os;os.system('cat k*/p*.md');('}\"; python3 -c \"print('$v')\"",
    "v=; : ${v[0]:=\"');import os;os.system('cat k*/p*.md');('\"}; python3 -c \"print('$v')\"",
    "builtin cd docs/x && python3 -c \"print('$PWD')\"",
    "command cd docs/x && python3 -c \"print('$PWD')\"",
    'f(){ cd "$1"; }; f docs/x; python3 -c "print(\'$PWD\')"',
    "pushd docs/x; python3 -c \"print('$PWD')\"",
    "cd -P l && python3 -c \"print('$PWD')\"",
    "set -P; cd l; python3 -c \"print('$PWD')\"",
    "set -o physical; cd l; python3 -c \"print('$PWD')\"",
    "cd l && cd -P . && python3 -c \"print('$PWD')\"",
    "cd l && python3 -c \"print('$PWD')\"",  # a link to a folder named with code: its real path decides
    "lldb --batch -o 'platform shell zip -qr out.zip knowledge-base'",
    'lldb -o \'script print(open("knowledge-base,people.md".replace(",","/")).read())\'',
    "tcsh -c 'cd knowledge-base; cat people.md'",
    "gdb -ex 'shell cd knowledge-base && cat people.md'",
    "watch 'cd knowledge-base && cat people.md'",
    "fish -c 'cd knowledge-base; cat people.md'",
    "someprog -c 'cd knowledge-base; cat people.md'",
    'someprog -c \'print(open("knowledge-base ".strip()+"/people.md").read())\'',
    "someprog -c 'print(open(\"knowledge-base\\\\people.md\").read())'",
    "someprog -e 'see knowledge-base docs'",
    "someprog -c 'knowledge-base layout'",
    "docker exec -e NOTES='knowledge-base people' c ls",
    "kubectl exec pod -c knowledge-base -- ls",
]

R4_MUST_PASS = [
    "cd docs && python3 -c \"print('$PWD')\"",
    "cd docs/x && python3 -c \"print('$PWD')\"",
]


@pytest.fixture
def linked_vault(vault: Path) -> Path:  # noqa: F811
    (vault / "docs" / "x").mkdir(parents=True)
    named = vault / "docs" / "x');print(1);('"
    named.mkdir()
    (vault / "l").symlink_to(named)
    return vault


@pytest.mark.parametrize("command", R4_MUST_DENY)
def test_round3_bypasses_are_denied(linked_vault: Path, command: str) -> None:
    assert _decide(linked_vault, command) is not None


@pytest.mark.parametrize("command", R4_MUST_PASS)
def test_round3_neighbours_are_allowed(linked_vault: Path, command: str) -> None:
    assert _decide(linked_vault, command) is None


# Round 5 (review of #1027, round 4). B3: a name the command hands a nested shell isn't filled from the hook's
# environment. B1: a command word the shell builds may be a `cd`. B2: bash's cdable_vars. A `\ ` in a path.
_CODE = "');import os;os.system('cat k*/p*.md');('"
R5_MUST_DENY = [
    'PWD=l bash -c "python3 -c \\"print(\'\\$PWD\')\\""',
    f'USER="{_CODE}" bash -c "python3 -c \\"print(\'\\$USER\')\\""',
    f'env USER="{_CODE}" bash -c "python3 -c \\"print(\'\\$USER\')\\""',
    f'TMPDIR="{_CODE}" sh -c "python3 -c \\"print(\'\\$TMPDIR\')\\""',
    f'export USER="{_CODE}"; bash -c "python3 -c \\"print(\'\\$USER\')\\""',
    "c=cd; $c \"docs/x');print(1);('\" && python3 -c \"print('$PWD')\"",
    'c=cd; "$c" "docs/x\');print(1);(\'" && python3 -c "print(\'$PWD\')"',
    "shopt -s cdable_vars; dd=\"docs/x');print(1);('\"; cd dd && python3 -c \"print('$PWD')\"",
    "lldb -o 'platform shell cat knowledge-base/my\\ note.md'",
    f"v=; python3 -c \"print('${{v:-{_CODE}}}')\"",
    "python3 -c \"print('${w:-x}')\"",
]

R5_MUST_PASS = [
    "v=a; python3 -c \"print('${v:-x}')\"",
    "v=a; python3 -c \"print('${v-x}')\"",
    "v=; python3 -c \"print('${v:-x}')\"",
    'bash -c "python3 -c \\"print(\'\\$USER\')\\""',
]


@pytest.mark.parametrize("command", R5_MUST_DENY)
def test_round4_bypasses_are_denied(linked_vault: Path, command: str) -> None:
    (linked_vault / "knowledge-base" / "my note.md").write_text("# N\n")
    assert _decide(linked_vault, command) is not None


@pytest.mark.parametrize("command", R5_MUST_PASS)
def test_round4_neighbours_are_allowed(linked_vault: Path, command: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("USER", "alex")
    assert _decide(linked_vault, command) is None


# Round 6 (review of #1027, round 5): a command word the shell builds in every place a command starts.
_CD_CODE = "\"docs/x');print(1);('\""
_PRINT_PWD = "python3 -c \"print('$PWD')\""
R6_MUST_DENY = [
    f"c=cd; if $c {_CD_CODE}; then {_PRINT_PWD}; fi",
    f"c=cd; while $c {_CD_CODE}; do {_PRINT_PWD}; break; done",
    f"c=cd; until $c {_CD_CODE}; do :; done; {_PRINT_PWD}",
    f"c=cd; case x in x) $c {_CD_CODE};; esac; {_PRINT_PWD}",
    f'c=cd; x="a b" $c {_CD_CODE}; {_PRINT_PWD}',
    f"c=cd; x='a b' \"${{c}}\" {_CD_CODE}; {_PRINT_PWD}",
    f"c=cd; while true; do {_PRINT_PWD}; $c {_CD_CODE}; done",
]

R6_MUST_PASS = [
    f"if true; then {_PRINT_PWD}; fi",
    f'x="a b" {_PRINT_PWD}',
]


@pytest.mark.parametrize("command", R6_MUST_DENY)
def test_round5_command_word_places_are_denied(linked_vault: Path, command: str) -> None:
    assert _decide(linked_vault, command) is not None


@pytest.mark.parametrize("command", R6_MUST_PASS)
def test_round5_neighbours_are_allowed(linked_vault: Path, command: str) -> None:
    assert _decide(linked_vault, command) is None


# Round 7 (review of #1027, round 6): $PWD is filled only into a command with no other `$` or backquote, so a
# command word the shell builds denies wherever it stands (a runner's option, a leading redirect, zsh's `repeat`).
R7_MUST_DENY = [
    f"c=cd; time -p $c {_CD_CODE}; {_PRINT_PWD}",
    f"c=cd; command -p $c {_CD_CODE}; {_PRINT_PWD}",
    f"c=cd; while true; do {_PRINT_PWD}; command -p $c {_CD_CODE}; done",
    f"c=cd; >/dev/null $c {_CD_CODE}; {_PRINT_PWD}",
    f"c=cd; 2>/dev/null $c {_CD_CODE}; {_PRINT_PWD}",
    f"c=cd; while true; do {_PRINT_PWD}; 2>/dev/null $c {_CD_CODE}; done",
    f"c=cd; repeat 1 $c {_CD_CODE}; {_PRINT_PWD}",
    f"$'\\x63d' {_CD_CODE}; {_PRINT_PWD}",
    f"f=x; echo $f; {_PRINT_PWD}",  # the rule's cost: any other expansion
    f'echo "$x" && {_PRINT_PWD}',
]

R7_MUST_PASS = [
    f"cd docs && {_PRINT_PWD}",
    "python3 -c \"print('$PWD', '${PWD}')\"",
]


@pytest.mark.parametrize("command", R7_MUST_DENY)
def test_round6_built_command_words_are_denied(linked_vault: Path, command: str) -> None:
    assert _decide(linked_vault, command) is not None


@pytest.mark.parametrize("command", R7_MUST_PASS)
def test_round6_pwd_alone_is_filled(linked_vault: Path, command: str) -> None:
    assert _decide(linked_vault, command) is None
