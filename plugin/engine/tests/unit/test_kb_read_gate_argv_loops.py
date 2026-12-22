"""kb-read-gate judges a program that loops over its operands as one that names them: ``for p in sys.argv[1:]``,
``ARGV.each { |p| … }``, ``for (const p of process.argv.slice(2))``, ``foreach ($argv as $p)``, ``for _, p in
ipairs(arg)``, ``for (p in commandArgs(TRUE))`` and perl's ``shift``. The loop's variable is an operand, exactly as
``sys.argv[1]`` is (follow-up to #824, which recorded such a loop as ``program_path`` and denied nothing):

- it only reads, and an operand is a KB note: denied;
- it writes each operand back, and every operand is a KB note: an edit, recorded as ``kb_edit``;
- it writes them back and one operand is outside the KB: what it read may land there, denied.

Each Python program is given both ways, on stdin (``python3 - … <<EOF``) and inline (``-c``): the gate's walk reads
both, and inline it reads the program twice (once as quoted, where ``[`` and ``{`` are blanked). ``raw_kb_read``
alone reads no here-document's program, whatever it opens, so its own answer is checked on the inline forms.

Synthetic vault only. tests/integration/test_kb_read_gate_zsh.py runs the forms that print a note under zsh;
tests/unit/test_hook_prefilter_differential.py (INTERPRETER_FORMS) holds the shell pre-filter to sending them to
Python.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scout.hooks import kb_read_gate as gate
from scout.kb.other_reads import FILE, other_reads
from scout.kb.program_reads import program_reads
from scout.kb.raw_read import raw_kb_read
from tests.unit.test_hooks_kb_read_gate import RUN, _denied, _payload

KB_DENY = "Scheduled runs don't read knowledge-base/"
KB = "knowledge-base/a.md knowledge-base/b.md"
MIXED = "knowledge-base/a.md docs/b.md"
DOCS = "docs/a.md docs/b.md"


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A home with a vault at ``~/Vault``: two KB notes, a context note, and two ordinary files."""
    h = tmp_path / "home"
    v = h / "Vault"
    for rel in ("knowledge-base/a.md", "knowledge-base/b.md", "action-items/context/x.md", "docs/a.md", "docs/b.md"):
        (v / rel).parent.mkdir(parents=True, exist_ok=True)
        (v / rel).write_text("x\n")
    (v / "scout-config.yaml").write_text("user: {}\n")
    monkeypatch.setenv("SCOUT_DATA_DIR", str(v))
    return h.resolve()


def _run(home: Path, command: str):
    return gate.run(stdin=_payload("Bash", {"command": command}, home / "Vault"), env={**RUN, "HOME": str(home)})


def _events(home: Path, kind: str) -> list[dict]:
    rows: list[dict] = []
    for path in sorted((home / "Vault" / ".scout-logs").glob("schedule-events-*.jsonl")):
        rows += [json.loads(line) for line in path.read_text().splitlines()]
    return [r["payload"] for r in rows if r["kind"] == f"kb_read_gate.{kind}"]


def _raw(command: str) -> bool:
    return raw_kb_read(command, cwd="/v", vault="/v")


def _py(body: str) -> list[str]:
    """A Python program on stdin, and the same program inline."""
    assert "'" not in body
    return [f"python3 - {{ops}} <<'EOF'\n{body}\nEOF", f"python3 -c '{body}' {{ops}}"]


def _inline(forms: list[str]) -> list[str]:
    """The forms ``raw_kb_read`` reads the program of: not a here-document's."""
    return [f for f in forms if "<<" not in f]


# ----- a loop that reads each operand -------------------------------------------------------------------------

PYTHON_READS = [
    *_py("import sys\nfor p in sys.argv[1:]:\n    print(open(p).read())"),
    *_py("import sys\nfor p in sys.argv[1:]:\n    with open(p) as f:\n        print(f.read())"),
    *_py("import sys\nfor p in sys.argv:\n    print(open(p).read())"),
    *_py('import sys\nfor p in sys.argv[1:3]:\n    print(open(p, "rb").read())'),
    *_py("import sys\nfor p in sorted(sys.argv[1:]):\n    print(open(p).read())"),
    *_py("import sys\nfor p in sorted(set(sys.argv[1:])):\n    print(open(p).read())"),
    *_py("import sys\nfor i, p in enumerate(sys.argv[1:], 1):\n    print(i, open(p).read())"),
    *_py("import sys\nfrom pathlib import Path\nfor p in sys.argv[1:]:\n    print(Path(p).read_text())"),
    *_py("import sys\nfrom pathlib import Path\nfor p in map(Path, sys.argv[1:]):\n    print(p.read_text())"),
    *_py("import sys\nfiles = sys.argv[1:]\nfor path in files:\n    print(open(path).read())"),
    *_py("import sys\nfiles = sorted(sys.argv[1:])\nfor path in files:\n    print(open(path).read())"),
    *_py('import sys, shutil\nfor p in sys.argv[1:]:\n    shutil.copy(p, "docs/")'),
    "python3 -c 'import sys; [print(open(p).read()) for p in sys.argv[1:]]' {ops}",
    "python3 -c 'import sys; print([open(p).read() for p in sys.argv[1:] if p])' {ops}",
]
RUBY_READS = [
    "ruby -e 'ARGV.each {{ |p| puts File.read(p) }}' {ops}",
    "ruby -e 'ARGV.each do |p|\n  puts File.read(p)\nend' {ops}",
    "ruby -e 'for p in ARGV\n  puts File.read(p)\nend' {ops}",
    "ruby -e 'for p in ARGV do puts File.read(p) end' {ops}",
    "ruby -e 'ARGV.each_with_index {{ |p, i| puts i, File.read(p) }}' {ops}",
    "ruby -e 'ARGV.sort.each {{ |p| puts IO.readlines(p) }}' {ops}",
    "ruby -e 'ARGV[0..].each {{ |p| File.open(p) {{ |f| puts f.read }} }}' {ops}",
    "ruby -e 'ARGV.drop(0).each {{ |p| puts File.read(p) }}' {ops}",
    "ruby -e '$*.each {{ |p| puts File.read(p) }}' {ops}",
    "ruby -e 'puts ARGV.map {{ |p| File.read(p) }}' {ops}",
    "ruby -e 'ARGV.each {{ puts File.read(_1) }}' {ops}",
    "ruby -e 'ARGV.each {{ puts File.read(it) }}' {ops}",
    "ruby - {ops} <<'EOF'\nARGV.each do |path|\n  puts File.read(path)\nend\nEOF",
]
JS = 'const fs = require("fs"); '


def _node(code: str) -> str:
    """``node -e`` of ``code`` (after ``fs`` is required), its braces kept through ``str.format``."""
    assert "'" not in code
    return "node -e '" + (JS + code).replace("{", "{{").replace("}", "}}") + "' {ops}"


NODE_READS = [
    _node('for (const p of process.argv.slice(1)) console.log(fs.readFileSync(p, "utf8"))'),
    _node('for (let p of process.argv.slice(1)) { console.log(fs.readFileSync(p, "utf8")) }'),
    _node("for (const [i, p] of process.argv.slice(1).entries()) console.log(i, fs.readFileSync(p))"),
    _node('process.argv.slice(1).forEach(p => console.log(fs.readFileSync(p, "utf8")))'),
    _node('process.argv.slice(1).forEach((p, i) => { console.log(fs.readFileSync(p, "utf8")) })'),
    _node('process.argv.slice(1).forEach(function (p) { console.log(fs.readFileSync(p, "utf8")) })'),
    _node('console.log(process.argv.slice(1).map(p => fs.readFileSync(p, "utf8")))'),
    _node('process.argv.forEach(p => console.log(fs.readFileSync(p, "utf8")))'),
    _node("const args = process.argv.slice(1); for (const p of args) console.log(fs.readFileSync(p))"),
    _node("const args = process.argv.slice(1); args.forEach(p => console.log(fs.readFileSync(p)))"),
    "node - {ops} <<'EOF'\n" + JS + "\nfor (const p of process.argv.slice(2)) {{\n"
    "  console.log(fs.readFileSync(p, 'utf8'))\n}}\nEOF",
]
OTHER_READS = [
    "php -r 'foreach (array_slice($argv, 1) as $p) {{ echo file_get_contents($p); }}' {ops}",
    "php -r 'foreach ($argv as $i => $p) {{ if ($i) echo file_get_contents($p); }}' {ops}",
    """lua -e 'for _, p in ipairs(arg) do print(io.open(p):read("a")) end' {ops}""",
    """lua -e 'for i, p in ipairs({{...}}) do print(io.open(p):read("a")) end' {ops}""",
    "Rscript -e 'for (p in commandArgs(trailingOnly = TRUE)) cat(readLines(p))' {ops}",
    "Rscript -e 'args <- commandArgs(TRUE); for (p in args) cat(readLines(p))' {ops}",
]
PERL_READS = [
    """perl -e 'while (my $p = shift) {{ open(F, "<", $p); print <F> }}' {ops}""",
    """perl -e 'while (defined(my $p = shift)) {{ open(my $f, "<", $p); print <$f> }}' {ops}""",
    """perl -e 'my $p = shift; open(F, "<", $p); print <F>' {ops}""",
    """perl -e 'my $p = shift; open(F, $p); print <F>' {ops}""",
    """perl -e 'open(F, shift); print <F>' {ops}""",
    """perl -e 'open(F, "<", shift); print <F>' {ops}""",
    """perl -e 'my $p = pop; open(F, "<", $p); print <F>' {ops}""",
    # these named @ARGV already, and stay denied
    """perl -e 'for my $p (@ARGV) {{ open(F, "<", $p); print <F> }}' {ops}""",
    """perl -e 'foreach (@ARGV) {{ open(F, $_); print <F> }}' {ops}""",
    """perl -e 'my ($p, $q) = @ARGV; open(F, "<", $p); print <F>' {ops}""",
]
LOOP_READS = [*PYTHON_READS, *RUBY_READS, *NODE_READS, *OTHER_READS, *PERL_READS]


@pytest.mark.parametrize("form", LOOP_READS)
def test_a_loop_over_kb_operands_that_reads_them_is_denied(home: Path, form: str) -> None:
    assert KB_DENY in _denied(_run(home, form.format(ops=KB))), form
    assert _events(home, "unresolved_read") == []  # judged, not recorded as a path built at run time


@pytest.mark.parametrize("form", LOOP_READS)
def test_one_kb_operand_among_others_is_enough(home: Path, form: str) -> None:
    assert KB_DENY in _denied(_run(home, form.format(ops="docs/a.md knowledge-base/b.md"))), form


@pytest.mark.parametrize("form", _inline(LOOP_READS))
def test_the_evals_judge_counts_the_loop_too(form: str) -> None:
    assert _raw(form.format(ops=KB)), form


@pytest.mark.parametrize("form", LOOP_READS)
def test_a_loop_over_operands_outside_the_kb_is_allowed(home: Path, form: str) -> None:
    assert _run(home, form.format(ops=DOCS)) is None, form
    assert not _raw(form.format(ops=DOCS)), form


@pytest.mark.parametrize("form", [f for f in LOOP_READS if "map(Path" not in f])
def test_a_loop_over_operands_outside_the_kb_is_not_recorded_as_built(home: Path, form: str) -> None:
    """The operands are the paths, as with ``sys.argv[1]``: nothing the gate can't place. (``map(Path, …)`` hands
    ``map`` a function to call, which scout.kb.python_text records whatever it is.)"""
    assert _run(home, form.format(ops=DOCS)) is None, form
    assert _events(home, "unresolved_read") == [], form


@pytest.mark.parametrize("form", [*PYTHON_READS[:2], RUBY_READS[0], NODE_READS[3], PERL_READS[0]])
def test_a_context_note_reached_from_its_folder_is_denied(home: Path, form: str) -> None:
    """No KB name in the command: only the walk, which knows where the shell is, can tell."""
    assert _denied(_run(home, "cd action-items; " + form.format(ops="context/x.md")))


# ----- a loop that writes each operand back -------------------------------------------------------------------

LOOP_EDITS = [
    *_py('import sys\nfor p in sys.argv[1:]:\n    s = open(p).read()\n    open(p, "w").write(s.replace("x", "y"))'),
    *_py(
        "import sys\nfrom pathlib import Path\nfor p in map(Path, sys.argv[1:]):\n"
        '    p.write_text(p.read_text().replace("x", "y"))'
    ),
    *_py(
        "import sys\nfor p in sys.argv[1:]:\n    with open(p) as f:\n        s = f.read()\n"
        '    with open(p, "w") as f:\n        f.write(s.replace("x", "y"))'
    ),
    *_py('import sys\nfiles = sys.argv[1:]\nfor p in files:\n    s = open(p).read()\n    open(p, "w").write(s)'),
    "ruby -e 'ARGV.each {{ |p| File.write(p, File.read(p).upcase) }}' {ops}",
    "ruby -e 'ARGV.each do |p|\n  s = File.read(p)\n  File.write(p, s.upcase)\nend' {ops}",
    _node('for (const p of process.argv.slice(1)) fs.writeFileSync(p, fs.readFileSync(p, "utf8").trim())'),
    _node('process.argv.slice(1).forEach(p => fs.writeFileSync(p, fs.readFileSync(p, "utf8").trim()))'),
    "php -r 'foreach (array_slice($argv, 1) as $p) {{ file_put_contents($p, strtoupper(file_get_contents($p))); }}' "
    "{ops}",
    "Rscript -e 'for (p in commandArgs(TRUE)) writeLines(toupper(readLines(p)), p)' {ops}",
]


@pytest.mark.parametrize("form", LOOP_EDITS)
def test_a_loop_rewriting_kb_operands_in_place_is_an_edit(home: Path, form: str) -> None:
    assert gate.DENY_INTERPRETER_KB_EDITS is False
    assert _run(home, form.format(ops=KB)) is None, form
    assert _events(home, "kb_edit") == [
        {"mode": RUN["SCOUT_MODE"], "targets": 2, "non_kb_targets": 0, "unplaced_targets": 0, "prints": 0}
    ]
    # ``map(Path, …)`` hands a call a function, so ``python_text`` counts a built path: recorded beside the edit
    built = [{"mode": RUN["SCOUT_MODE"], "categories": ["program_path"]}] if "map(Path" in form else []
    assert _events(home, "unresolved_read") == built
    assert not _raw(form.format(ops=KB)), form  # an edit is no read to the evals' judge either


@pytest.mark.parametrize("form", LOOP_EDITS)
def test_a_loop_rewriting_one_kb_operand_is_an_edit(home: Path, form: str) -> None:
    assert _run(home, form.format(ops="knowledge-base/a.md")) is None, form
    assert [e["targets"] for e in _events(home, "kb_edit")] == [1]
    assert not _raw(form.format(ops="knowledge-base/a.md")), form


@pytest.mark.parametrize("form", LOOP_EDITS)
def test_a_loop_rewriting_operands_with_one_outside_the_kb_copies_out(home: Path, form: str) -> None:
    assert "knowledge-base/" in _denied(_run(home, form.format(ops=MIXED))), form
    assert _events(home, "kb_edit") == []
    if "<<" not in form:
        assert _raw(form.format(ops=MIXED)), form


@pytest.mark.parametrize("form", LOOP_EDITS)
def test_a_loop_rewriting_files_outside_the_kb_is_allowed(home: Path, form: str) -> None:
    assert _run(home, form.format(ops=DOCS)) is None, form
    assert _events(home, "kb_edit") == []
    assert not _raw(form.format(ops=DOCS)), form


@pytest.mark.parametrize("form", LOOP_EDITS)
def test_the_edit_switch_denies_the_loop_edit(home: Path, monkeypatch: pytest.MonkeyPatch, form: str) -> None:
    monkeypatch.setattr(gate, "DENY_INTERPRETER_KB_EDITS", True)
    assert KB_DENY in _denied(_run(home, form.format(ops=KB))), form
    assert _events(home, "kb_edit") == []


@pytest.mark.parametrize(
    "form", _py('import sys\nfor p in sys.argv[1:]:\n    open("docs/out.md", "a").write(open(p).read())')
)
def test_a_loop_writing_what_it_read_to_a_spelled_file_outside_the_kb_copies_out(home: Path, form: str) -> None:
    assert "knowledge-base/" in _denied(_run(home, form.format(ops=KB)))
    if "<<" not in form:
        assert _raw(form.format(ops=KB))


# ----- what stays as it was -----------------------------------------------------------------------------------

NAMES_ONLY = [
    "python3 -c 'import sys\nfor p in sys.argv[1:]: print(p)' {ops}",
    "python3 -c 'import sys, os\nfor p in sys.argv[1:]: print(os.path.exists(p))' {ops}",
    "ruby -e 'ARGV.each {{ |p| puts p }}' {ops}",
    _node("process.argv.slice(1).forEach(p => console.log(p))"),
]


@pytest.mark.parametrize("form", NAMES_ONLY)
def test_a_loop_that_only_names_its_operands_reads_nothing(home: Path, form: str) -> None:
    assert _run(home, form.format(ops=KB)) is None, form
    assert not _raw(form.format(ops=KB)), form


BUILT_FROM_OPERANDS = [
    # the loop goes over what a file holds, or names the operands build: paths the gate can't place
    *_py("import sys\nfor p in open(sys.argv[1]).read().split():\n    print(open(p).read())"),
    *_py("import sys, json\nfor p in json.load(open(sys.argv[1])):\n    print(open(p).read())"),
    # the program adds to the list: what it adds is no operand
    *_py("import sys\nsys.argv += open(sys.argv[1]).read().split()\nfor p in sys.argv[1:]:\n    print(open(p).read())"),
    *_py(
        "import sys\nfiles = sys.argv[1:]\nfiles.extend(open(files[0]).read().split())\n"
        "for p in files:\n    print(open(p).read())"
    ),
    "ruby -e 'ARGV.concat(File.readlines(ARGV[0])); ARGV.each {{ |p| puts File.read(p.strip) }}' {ops}",
    "ruby -e 'File.readlines(ARGV[0]).each {{ |p| puts File.read(p.strip) }}' {ops}",
    # the loop's variable is changed where it stands: no longer the operand alone
    """ruby -e 'ARGV.each {{ |p| p.sub!("a", "b"); puts File.read(p) if File.exist?(p) }}' {ops}""",
    """ruby -e 'ARGV.each {{ |p| p << ".bak"; puts File.read(p) if File.exist?(p) }}' {ops}""",
    *_py('import sys\nfor p in sys.argv[1:]:\n    p += ".bak"\n    print(open(p).read())'),
    """perl -e 'for my $p (@ARGV) {{ $p =~ s/a/b/; open(F, "<", $p); print <F> }}' {ops}""",
    """perl -e 'my $p = shift; $p .= ".bak"; open(F, "<", $p); print <F>' {ops}""",
    _node('fs.readFileSync(process.argv[1], "utf8").split("\\n").forEach(p => fs.readFileSync(p))'),
    """perl -e 'sub r {{ my $p = shift; open(F, "<", $p); print <F> }} r("docs/" . "a.md")' {ops}""",
]


@pytest.mark.parametrize("form", BUILT_FROM_OPERANDS)
def test_a_loop_over_something_made_from_the_operands_is_still_recorded(home: Path, form: str) -> None:
    assert _run(home, form.format(ops="docs/a.md")) is None, form
    assert _events(home, "unresolved_read") == [{"mode": RUN["SCOUT_MODE"], "categories": ["program_path"]}], form


@pytest.mark.parametrize("form", BUILT_FROM_OPERANDS)
def test_the_unresolved_switch_still_denies_it(home: Path, monkeypatch: pytest.MonkeyPatch, form: str) -> None:
    monkeypatch.setattr(gate, "DENY_UNRESOLVED_READS", True)
    assert _run(home, form.format(ops="docs/a.md")) is not None, form


def test_a_loop_variable_set_to_a_kb_path_elsewhere_is_still_a_kb_read(home: Path) -> None:
    for form in _py('import sys\nfor p in sys.argv[1:]:\n    pass\np = "knowledge-base/a.md"\nprint(open(p).read())'):
        assert KB_DENY in _denied(_run(home, form.format(ops=DOCS))), form
    perl = """perl -e 'for my $p (@ARGV) {{ }} $p = "knowledge-base/a.md"; open(F, "<", $p); print <F>' {ops}"""
    assert KB_DENY in _denied(_run(home, perl.format(ops=DOCS)))


# ----- the readers' own answers -------------------------------------------------------------------------------

OPS = [("f1", FILE), ("f2", FILE)]


@pytest.mark.parametrize(
    ("argv", "stdin"),
    [
        (["python3", "-c", "import sys\nfor p in sys.argv[1:]:\n    open(p)", "f1", "f2"], []),
        (["python3", "-", "f1", "f2"], ["import sys\nfor p in sys.argv[1:]:\n    open(p)"]),
        (["python3", "-c", "import sys\nxs = sys.argv[1:]\nfor p in xs:\n    open(p)", "f1", "f2"], []),
        (["ruby", "-e", "ARGV.each { |p| File.read(p) }", "f1", "f2"], []),
        (["ruby", "-e", "ARGV.each do |p| File.read(p) end", "f1", "f2"], []),
        (["node", "-e", "for (const p of process.argv.slice(1)) fs.readFileSync(p)", "f1", "f2"], []),
        (["node", "-e", "process.argv.slice(1).forEach(p => fs.readFileSync(p))", "f1", "f2"], []),
        (["bun", "-e", "for (const p of Bun.argv.slice(2)) fs.readFileSync(p)", "f1", "f2"], []),
        (["php", "-r", "foreach ($argv as $p) { readfile($p); }", "f1", "f2"], []),
        (["lua", "-e", "for _, p in ipairs(arg) do io.open(p) end", "f1", "f2"], []),
        (["Rscript", "-e", "for (p in commandArgs(TRUE)) readLines(p)", "f1", "f2"], []),
    ],
)
def test_the_loops_variable_is_the_operands(argv: list[str], stdin: list[str]) -> None:
    found = program_reads(argv[0], argv[1:], stdin)
    assert found is not None
    assert (found.reads, found.built, found.literal, found.spelled) == (OPS, False, [], []), argv


@pytest.mark.parametrize(
    ("program", "built"),
    [
        ("import sys\nfor p in sys.argv[1:]:\n    open(p, 'w').write(open(p).read())", False),
        # ``python_text`` records any call handed a function, ``map(Path, …)`` too.
        (
            "import sys\nfrom pathlib import Path\nfor p in map(Path, sys.argv[1:]):\n    p.write_text(p.read_text())",
            True,
        ),
    ],
)
def test_a_loop_that_writes_its_variable_writes_its_operands(program: str, built: bool) -> None:
    several = program_reads("python3", ["-c", program, "f1", "f2"])
    assert several is not None and several.argv_writes and not several.writes_built
    assert several.built is built
    one = program_reads("python3", ["-c", program, "f1"])
    assert one is not None and one.operand_writes and not one.argv_writes


@pytest.mark.parametrize(
    "program",
    [
        "while (my $p = shift) { open(F, '<', $p); print <F> }",
        "my $p = shift; open(F, $p); print <F>",
        "open(F, shift); print <F>",
        "for my $p (@ARGV) { open(F, '<', $p); print <F> }",
        "my ($p) = @ARGV; open(F, '<', $p); print <F>",
        "my $p = $ARGV[0]; open(F, '<', $p); print <F>",
    ],
)
def test_perls_operands_by_shift_or_a_loop_are_reads_and_nothing_built(program: str) -> None:
    found = other_reads("perl", ["-e", program, "f1", "f2"])
    assert found is not None
    assert (found.reads, found.built, found.literal) == (OPS, False, []), program


@pytest.mark.parametrize(
    "program",
    [
        "my @l = (1, 2); my $n = shift @l; print $n",  # another array's
        "my $h = {}; my $n = shift(@{$h->{l}}); print $n",
        "sub f { my $self = shift->new; $self }",
    ],
)
def test_perls_shift_of_another_list_reads_no_operand(program: str) -> None:
    found = other_reads("perl", ["-e", program, "f1"])
    assert found is None or found.reads == [], program


def test_perls_shift_in_a_subs_body_reads_no_operand_and_stays_built() -> None:
    """In a sub ``shift`` takes the sub's own arguments: the scalar may be any path, so it stays a path built at
    run time, and no operand is read by it. One the program hands the sub is (``r(shift)``, ``r(@ARGV)``)."""
    found = other_reads("perl", ["-e", "sub r { my $p = shift; open(F, $p); print <F> } r($x)", "f1"])
    assert found is not None and found.built and found.reads == []
    for call in ("r(shift)", "r(@ARGV)", "r($_) for @ARGV", "my $c = sub { r(shift) }; $c->(shift)"):
        found = other_reads("perl", ["-e", f"sub r {{ my $p = shift; open(F, $p); print <F> }} {call}", "f1"])
        assert found is not None and found.reads == [("f1", FILE)], call


@pytest.mark.parametrize(
    "form",
    [
        """perl -e 'sub f {{ print "{{" }} open(F, "<", shift); print <F>' {ops}""",
        """perl -e 'sub f {{ print q({{) }} open(F, "<", shift); print <F>' {ops}""",
        """perl -e 'sub f {{ $_[0] =~ m/\\{{/ }} open(F, "<", shift); print <F>' {ops}""",
    ],
)
def test_a_brace_a_subs_body_hides_does_not_hide_a_shift_after_it(home: Path, form: str) -> None:
    """A ``{`` in a string, a ``q{…}``, a regex or a comment is no block's: the sub's body is kept, not dropped to
    the end of the program, so the ``shift`` after it still reads the KB operand."""
    assert KB_DENY in _denied(_run(home, form.format(ops="knowledge-base/a.md"))), form
    assert _raw(form.format(ops="knowledge-base/a.md")), form


@pytest.mark.parametrize(
    "body",
    ['print "{"', "print q{x}, q<{>", "$_[0] =~ /\\{/", "1 # {", "print <<X;\n{\nX\n", "my $x = 1"],
)
def test_perl_keeps_a_subs_body_it_cannot_be_sure_of(body: str) -> None:
    found = other_reads("perl", ["-e", f"sub f {{ {body} }} open(F, '<', shift); print <F>", "f1"])
    assert found is not None and ("f1", FILE) in found.reads, body  # ``q<{>`` is read as a ``<…>`` of its own too
    never_closes = other_reads("perl", ["-e", "sub f { if (1) { 1 } open(F, '<', shift); print <F>", "f1"])
    assert never_closes is not None and never_closes.reads == [("f1", FILE)]


@pytest.mark.parametrize(
    "form",
    [
        """perl -e 'my %h = (a => 1); print $h{{shift}} // "none"' {ops}""",  # a hash key
        """perl -e 'my $q = Queue->new; print $q->shift' {ops}""",  # a method
        """perl -e 'sub first {{ my $x = shift; return $x + 1 }} print first(2)' {ops}""",  # the sub's own argument
    ],
)
def test_perls_shift_that_takes_no_operand_reads_no_kb_operand(home: Path, form: str) -> None:
    assert _run(home, form.format(ops=KB)) is None, form
    assert _events(home, "unresolved_read") == []
    assert not _raw(form.format(ops=KB)), form
