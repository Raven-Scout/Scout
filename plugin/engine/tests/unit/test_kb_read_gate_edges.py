"""The KB read gate's edges in a scheduled run: the less common branches of the interpreter, edit, link and script
judging (scout.kb.program_reads, other_reads, live_run, raw_read, python_text, trusted_scripts), each with the
form that reaches it. Synthetic vaults and programs only."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scout.hooks import kb_read_gate as gate
from scout.kb import planted_links
from scout.kb.other_reads import other_reads
from scout.kb.program_reads import program_reads
from scout.kb.python_text import text_checker
from scout.kb.raw_read import raw_kb_read
from tests.unit.test_kb_read_gate_scripts_and_text import PARSER, _categories, _run
from tests.unit.test_kb_read_gate_scripts_and_text import home as home  # noqa: PLC0414 - the fixture

N = "knowledge-base/a.md"


def _deny(out: dict | None) -> bool:
    return out is not None and out["hookSpecificOutput"]["permissionDecision"] == "deny"


def _raw(command: str) -> bool:
    return raw_kb_read(command, in_kb=False, cwd="/v", vault="/v")


# ----- what a program spells -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "args", "expected"),
    [
        # php: a file a --define setting loads, code run before each line (-B, joined or apart)
        ("php", ["--define", f"auto_prepend_file={N}", "-r", "echo 1;"], {"reads": [(N, "file")]}),
        ("php", ["-B", f"readfile('{N}');", "-R", "echo 1;"], {"literal": [N]}),
        ("php", [f"-Breadfile('{N}');", "-r", "echo 1;"], {"literal": [N]}),
        # escapes: lua's decimal, an escape that isn't octal, Python's named one (unreadable: built)
        ("lua", ["-e", 'io.open("\\107nowledge-base/a.md"):read("a")'], {"literal": [N]}),
        ("python3", ["-c", 'open("a\\8").read()'], {"literal": ["a\\8"]}),
        ("python3", ["-c", 'open("\\N{LATIN SMALL LETTER K}nowledge-base/a.md").read()'], {"built": True}),
        # pathlib under another name
        (
            "python3",
            ["-c", f'from pathlib import PurePath as Q, Path as P\nprint(P("{N}").read_text())'],
            {"literal": [N]},
        ),  # fmt: skip
        ("python3", ["-c", f'import pathlib as pl\nprint(pl.Path("{N}").read_text())'], {"literal": [N]}),
        # loops: enumerate over a listing, a listing of a folder it builds, a pattern it builds, padded calls
        (
            "python3",
            [
                "-c",
                'import glob\nfor i, f in enumerate( glob.glob("knowledge-base/*.md") ):\n    print(open(f).read())',
            ],
            {"spelled": [("knowledge-base", "covers", "as-is"), ("knowledge-base/*.md", "file", "glob")]},
        ),  # fmt: skip
        (
            "python3",
            [
                "-c",
                "import sys\nfrom pathlib import Path\nfor f in Path(sys.argv[1]).glob('*.md'):\n"
                "    print(open(f).read())",
                "x",
            ],
            {"reads": [("x", "folder")], "built": True},
        ),  # fmt: skip
        (
            "python3",
            [
                "-c",
                "from pathlib import Path\np = input()\nfor f in Path('knowledge-base').glob(p):\n"
                "    print(open(f).read())",
            ],
            {"built": True},
        ),  # fmt: skip
        ("python3", ["-c", f'for p in sorted( ["{N}"] ):\n    print(open(p).read())'], {"literal": [N]}),
        # a hard link the other way round (Path(target).link_to(link)): a copy
        (
            "python3",
            ["-c", f'from pathlib import Path\nPath("{N}").link_to("docs/x.md")'],
            {"spelled": [(N, "covers", "as-is")], "writes": ["docs/x.md"], "links": True},
        ),  # fmt: skip
        # a folder its operand names, walked: read as a folder it lists, all of it
        (
            "python3",
            ["-c", "import os, sys\nfor r, _, fs in os.walk(sys.argv[1]):\n    print(fs)", "knowledge-base"],
            {"reads": [("knowledge-base", "covers")], "imports": []},
        ),  # fmt: skip
        # links it can't place
        ("python3", ["-c", "import os\nos.symlink()"], {"links_built": True}),
        ("python3", ["-c", "import os, sys\nos.symlink('../a', sys.argv[1])", "x"], {"links_built": True}),
        # an argument list from a split it can't read
        ("python3", ["-c", "import subprocess\nsubprocess.run(x.split())"], {"runs_built": True}),
        ("python3", ["-c", "import shlex, subprocess\nsubprocess.run(shlex.split('git \"x'))"], {"runs_built": True}),
        # a print with no arguments, a KB name past an f-string's static part
        ("Rscript", ["-e", 'x <- readLines("a"); writeLines()'], {"prints": True}),
        ("python3", ["-c", 'd = "x"\nprint(open(f"{d}/knowledge-base/a.md").read())'], {"unaccounted": True}),
        # an escape that spells the KB in a program the text check can't vouch for, or can't decode
        ("ruby", ["-e", 'x = "\\x6bnowledge-base/a.md"; puts File.read("a")'], {"unaccounted": True}),
        (
            "python3",
            ["-c", 'x = "\\N{LATIN SMALL LETTER A}"\ngetattr(x, "y")\nopen("a").read()'],
            {"unaccounted": True},
        ),
    ],
)
def test_program_reads_edges(name: str, args: list[str], expected: dict) -> None:
    found = program_reads(name, args)
    assert found is not None, args
    assert {key: getattr(found, key) for key in expected} == expected, args


def test_a_python_import_list_names_each_module_bare() -> None:
    from scout.kb.program_reads import _python_imports

    assert _python_imports("import os, sys") == []
    assert _python_imports("import a.b, c as d\nfrom e.f import g") == ["a", "c", "e"]


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        (["-e", 'print "symlink here"; 1'], {"links_built": False, "built": False}),  # a link word inside a string
        (["-e", "link($x, $y)"], {"built": True, "writes_built": True}),
        (["-e", 'symlink($x, "docs/l")'], {"links_built": True}),
        (["-e", 'eval "print 1"'], {"evals": True, "built": True}),
    ],
)
def test_perl_links_and_evals(args: list[str], expected: dict) -> None:
    found = other_reads("perl", args)
    assert found is not None
    assert {key: getattr(found, key) for key in expected} == expected


def test_sqlite3_refuses_a_file_it_builds_or_a_script_it_reads() -> None:
    """A readfile path SQL builds may be any file, and `.read`'s script is text the gate can't read (#911 review,
    round 3: sqlite3 is an allowlist)."""
    built = other_reads("sqlite3", ["db", "select readfile(name) from t"])
    assert built is not None and built.sqlite_refused
    named = other_reads("sqlite3", ["db", f".read {N}"])
    assert named is not None and named.sqlite_refused


# ----- what the text check vouches for ---------------------------------------------------------------------

L = '"knowledge-base/a.md"'


@pytest.mark.parametrize(
    ("program", "text"),
    [
        (f"def f(s):\n    return s\ng = f\nprint(f({L}))", False),  # its function handed on: calls unseen
        (f"def f(s):\n    print(s)\nf(s={L})", True),
        (f"def f(s):\n    print(s)\nf(t={L})", False),
        (f"def g(t):\n    pass\ndef f(s):\n    print(s.find({L}))\nf('a')", True),
        (f"def f(s):\n    print(s.find({L}))\nf(*['a'])", False),
        (f"def f(s):\n    print(s.find({L}))\nf()", False),
        (f"print(getattr('a', 'upper')())\nprint({L})", False),
        (f"x = {L}.upper\nprint(x())", False),
        (f"x: {L} = 'a'\nprint(x)", False),
        (f"def f():\n    if True:\n        return {L}\n    return 'b'\nprint(f())", True),
        (f"s = 'a' * -1\nprint(s.find({L}))", True),
        (f"s = ('a' == 'b')\nprint(s.find({L}))", True),
        (f"def f():\n    return f()\ns = f()\nprint(s.find({L}))", True),
        (f"from os import sep\nprint({L}.replace('a', sep))", False),
        (f"with {L}:\n    pass", False),
    ],
)
def test_text_check_edges(program: str, text: bool) -> None:
    checker = text_checker(program)
    assert checker is not None
    assert checker.is_text(program.index("knowledge-base")) is text


# ----- edits that do something else ------------------------------------------------------------------------


@pytest.mark.parametrize(
    "command",
    [
        # a KB name in a comment beside the edit
        f'python3 -c \'p="{N}"; open(p,"w").write(open(p).read())  # knowledge-base/b.md\'',
        # a link perl can't place, alongside an in-place edit
        f"perl -pi -e 'BEGIN{{symlink($ENV{{X}}, \"docs/l\")}} s/a/b/' {N}",
        # an in-place edit that also writes a file outside the KB by name, or reads a note it doesn't rewrite
        f"ruby -i -pe 'File.write(\"docs/o.txt\", $_)' {N}",
        f"ruby -i -pe 'File.read(\"knowledge-base/b.md\")' {N} docs/a.md",
    ],
)
def test_an_edit_that_does_something_else_is_denied(home: Path, command: str) -> None:
    assert _deny(_run(home, command)), command


@pytest.mark.parametrize(
    ("command", "read"),
    [
        (f'python3 -c \'p="{N}"; open(p,"w").write(open(p).read())  # knowledge-base/b.md\'', True),
        (f'python3 -c \'p="{N}"; t=open(p).read(); open(p,"w").write(t); open("docs/"+t[:3],"w")\'', True),
        (f'python3 -c \'t=open("{N}").read(); open(t[:3], "w").write(t)\'', True),
        (f"python3 -c 'import sys; t=open(sys.argv[1]).read(); open(sys.argv[2],\"w\").write(t)' {N} docs/x", True),
        (f'ruby -i -pe \'File.write("knowledge-base/b.md", "x")\' {N} docs/a.md', True),
        ("python3 -c 'import os; os.symlink(input(), \"docs/l\")'", True),
        (
            'python3 -c \'import subprocess; subprocess.run(["cat", "knowledge-base/b.md"]); '
            'open("knowledge-base/c.md", "w").write("x")\'',
            True,
        ),
        # edits of a note and a vault file it reads: an edit, not counted
        (
            f'python3 -c \'p="docs/a.md"; q="{N}"; s=open(p).read()+open(q).read(); '
            'open(p,"w").write(s); open(q,"w").write(s)\'',
            False,
        ),
        # a script run through `uv run`: python runs it
        (f"uv run x.py {N}", True),
    ],
)
def test_the_evals_judge_edges(command: str, read: bool) -> None:
    assert _raw(command) is read, command


# ----- Scout's own script, and a run's own ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "command",
    [
        f"timeout abc python3 {PARSER} {N}",  # a timeout without a duration: not a plain runner
        # something before it in a loop, a group or `bash -c` may set what Python reads
        f"for i in 1; do export PYTHONPATH=docs; python3 {PARSER} {N}; done",
        f"(export X=1; python3 {PARSER} {N})",
        f"bash -c 'export X=1; python3 {PARSER} {N}'",
    ],
)
def test_scouts_script_run_not_bare_given_a_note_is_denied(home: Path, command: str) -> None:
    assert _deny(_run(home, command)), command


def test_scouts_script_given_no_note_copies_nothing_out(home: Path) -> None:
    assert _run(home, f"python3 {PARSER} docs/a.md docs/b.html") is None


def test_scouts_script_after_a_vault_script_is_denied_when_unresolved_reads_are(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(gate, "DENY_UNRESOLVED_READS", True)
    assert _deny(_run(home, f"python3 scripts/mine.py; python3 {PARSER} {N}"))


@pytest.mark.parametrize(
    "command",
    [
        "groovy {T}/x.groovy " + N,  # no inline form to judge it as
        'python3 {T}/x.py "$(echo ' + N + ')"',  # a substitution the shell runs first may write it
    ],
)
def test_a_run_script_the_gate_cant_judge_inline_is_recorded(home: Path, tmp_path: Path, command: str) -> None:
    (tmp_path / "x.groovy").write_text("println 1\n")
    (tmp_path / "x.py").write_text("print(1)\n")
    out = _run(home, command.format(T=tmp_path))
    assert out is None or _deny(out)
    assert out is not None or any("script_kb_operand" in c or "program_path:run_script" in c for c in _categories(home))


def test_a_run_script_that_isnt_utf8_is_recorded_not_read(home: Path, tmp_path: Path) -> None:
    (tmp_path / "x.py").write_bytes(b"print('\xff')\n")
    assert _run(home, f"python3 {tmp_path}/x.py {N}") is None
    assert any("script_kb_operand" in c for c in _categories(home))


# ----- the once-per-run record's edges -----------------------------------------------------------------------


def test_the_old_store_is_neither_read_nor_written(home: Path) -> None:
    """Up to v0.18.36 the record lived in the owner's store; one left there (even naming this run) skips nothing."""
    store = home / ".local/state/scout/scout-kb-read-gate-scripts.json"
    store.parent.mkdir(parents=True)
    old = json.dumps({"runs": {"s1": ["0" * 24]}})
    store.write_text(old)
    assert _run(home, "python3 scripts/mine.py") is None
    assert sum("program_path:vault_script" in c for c in _categories(home)) == 1
    assert store.read_text() == old


def test_the_record_needs_no_store_write(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A run's sandbox denies the hook the owner's store (EPERM): with every store write refused, the script is still
    recorded once per run and nothing is logged to engine-errors."""
    from scout import safe_write

    def refuse(*_a, **_k):
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(safe_write, "atomic_write_text", refuse)
    monkeypatch.setattr(safe_write, "atomic_write_bytes", refuse)
    for _ in range(2):
        assert _run(home, "python3 scripts/mine.py") is None
    assert sum("program_path:vault_script" in c for c in _categories(home)) == 1
    assert not list(home.rglob("engine-errors.jsonl"))


# ----- what the gate's handlers can't see ------------------------------------------------------------------


def test_a_tree_it_cant_open_is_unknown(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(_self: Path) -> bool:
        raise OSError("gone")

    monkeypatch.setattr(Path, "is_dir", broken)
    assert planted_links.tree_reaches_kb(tmp_path, tmp_path) is None


def test_trusted_scripts_import_scan_edges() -> None:
    from scout.kb.trusted_scripts import _import_names

    assert _import_names(b"def (") is None  # doesn't parse
    assert _import_names(b"from . import y\n") == {"y"}
    assert _import_names(b"m = __import__('x')\n") is None  # a name it builds


def test_an_entry_it_cant_look_at_beside_a_script_takes_its_trust(tmp_path: Path, monkeypatch) -> None:
    from scout.kb.trusted_scripts import _foreign_modules

    (tmp_path / "x.py").write_text("")

    def broken(_self: Path) -> bool:
        raise OSError("gone")

    monkeypatch.setattr(Path, "is_dir", broken)
    assert _foreign_modules(tmp_path, tmp_path, [], {"x"}) is True


# ----- what the gate can't resolve -------------------------------------------------------------------------


def test_a_tree_from_a_folder_it_cant_name_makes_a_read_below_where_it_lands_a_kb_read(home: Path) -> None:
    assert _deny(_run(home, 'cp -R "$SRC" docs/k; cat docs/k/a.md'))


def test_a_script_path_it_cant_resolve_given_a_note_is_recorded_or_denied(home: Path) -> None:
    out = _run(home, f'python3 "$S" {N}')
    assert _deny(out) or any("program_path" in c for c in _categories(home))


def test_a_module_folder_it_cant_resolve_is_no_module_the_run_wrote(home: Path) -> None:
    out = _run(home, f"PYTHONPATH=\"$X\" python3 -c 'import mymod; print(1)' {N}")
    assert out is None
    assert any("script_kb_operand" in c for c in _categories(home))


@pytest.mark.parametrize("shell", ["bash -e", "sh --", "bash -o pipefail"])
def test_a_shell_with_flags_running_a_run_script_given_a_note_is_recorded(
    home: Path, tmp_path: Path, shell: str
) -> None:
    (tmp_path / "x.sh").write_text("echo 1\n")
    assert _run(home, f"{shell} {tmp_path}/x.sh {N}") is None
    assert any("script_kb_operand" in c for c in _categories(home))
