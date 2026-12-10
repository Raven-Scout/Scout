"""kb-read-gate refuses a sqlite3 call in a scheduled run that takes commands the gate can't check.

sqlite3 runs dot-commands, and ``.shell``/``.system`` run any program: ``echo '.shell cat <note>' | sqlite3
:memory:`` read a KB note while ``cat <note>`` was denied, since the gate judged only sqlite3's operands, never
what it reads on its stdin. So in a run sqlite3 takes SQL only as operands: no commands on its stdin (a pipe, a
here-document, a here-string, a ``<`` file, or nothing at all, when it has no SQL operand), none from a file
(``-init``, ``.read``), no text the shell fills in, and no dot-command or SQL function that runs a program or
loads code. A stopgap that fails closed, with no SQL parser.

Every form was measured on sqlite3 3.41 (macOS): ``.sh`` runs ``.shell``, ``. shell`` and ``."sh"`` do too,
``.import '|…'`` and ``.once '|…'`` run their command, ``edit('x', PROG)`` runs PROG, and with a SQL operand
sqlite3 never reads its stdin. Synthetic vault only. tests/unit/test_hook_prefilter_differential.py holds the shell
pre-filter to sending every form here to Python.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from scout.hooks import kb_read_gate as gate
from scout.kb.live_run import SQLITE_UNCHECKED, _sqlite_runs
from tests.unit.test_hooks_kb_read_gate import RUN, _denied, _payload

NOTE = "knowledge-base/people/sam.md"

# Each of the three the gate let through before this change, then every other way in.
MUST_DENY = [
    f"echo '.shell cat {NOTE}' | sqlite3 :memory:",
    f"sqlite3 :memory: <<EOF\n.shell cat {NOTE}\nEOF",
    f"sqlite3 :memory: <<E'O'F\n.shell cat {NOTE}\nEOF",
    # stdin, any way: a here-string, a `<` file, `<<-`, a quoted delimiter, nothing at all, a pipe into a group
    "sqlite3 :memory: <<< '.shell touch PWNED'",
    "sqlite3 :memory: < cmds.sql",
    "sqlite3 :memory: <<-'EOF'\n\t.shell touch PWNED\n\tEOF",
    'sqlite3 :memory: <<"EOF"\n.shell touch PWNED\nEOF',
    "sqlite3 db.sqlite",
    "sqlite3",
    "printf '.system id\\n' | SQLITE3 :memory:",
    "cat cmds.sql | /usr/bin/sqlite3 db.sqlite",
    "echo '.tables' | sqlite3 db.sqlite 'select 1;'",  # it wouldn't read it: refused all the same
    "sqlite3 db.sqlite 'select 1;' < cmds.sql",
    # a dot-command that runs a program, in any spelling sqlite3 takes
    "sqlite3 :memory: '.shell touch PWNED'",
    "sqlite3 :memory: '.system touch PWNED'",
    "sqlite3 :memory: '.sh touch PWNED'",
    "sqlite3 :memory: '.sys touch PWNED'",
    "sqlite3 :memory: '. shell touch PWNED'",
    "sqlite3 :memory: '.\"sh\" touch PWNED'",
    "sqlite3 :memory: '.SHELL touch PWNED'",
    "sqlite3 :memory: 'select 1;' '.shell touch PWNED'",
    'sqlite3 :memory: "select 1;\n.shell touch PWNED"',
    "sqlite3 -cmd '.shell touch PWNED' :memory: 'select 1;'",
    "sqlite3 --cmd '.shell touch PWNED' :memory: 'select 1;'",
    "sqlite3 -cmd '.shell touch PWNED' -version",
    "sqlite3 :memory: \".once '|sh -c id'\" 'select 1;'",
    "sqlite3 :memory: '.output |sh' 'select 1;'",
    "sqlite3 :memory: \".import '|cat cmds.sql' t\"",
    "sqlite3 :memory: '.trace |sh' 'select 1;'",
    "sqlite3 :memory: '.once -e' 'select 1;'",
    "sqlite3 :memory: '.excel' 'select 1;'",
    # commands from a file, or code it loads
    "sqlite3 :memory: '.read cmds.sql'",
    "sqlite3 -init cmds.sql :memory: 'select 1;'",
    "sqlite3 --init cmds.sql :memory: 'select 1;'",
    "sqlite3 :memory: '.load ./x'",
    "sqlite3 :memory: \"select load_extension('./x');\"",
    # SQL functions that run a program
    "sqlite3 :memory: \"select edit('x', 'touch PWNED');\"",
    "sqlite3 :memory: \"select EDIT ('x', 'touch PWNED');\"",
    # text the shell fills in at run time
    'c=".shell touch PWNED"; sqlite3 :memory: "$c"',
    'sqlite3 :memory: "$(cat cmds.sql)"',
    "sqlite3 :memory: `cat cmds.sql`",
    "IFS=,; x=':memory:,.shell touch PWNED'; sqlite3 $x 'select 1;'",
    # run by another program
    f"echo '.shell cat {NOTE}' | xargs sqlite3 :memory:",
    "find . -name db.sqlite -exec sqlite3 {} '.shell touch PWNED' ';'",
    'sh -c "echo .shell touch PWNED | sqlite3 :memory:"',
    "env sqlite3 :memory: '.shell touch PWNED'",
    "f() { sqlite3 :memory:; }; echo '.shell touch PWNED' | f",
]

# No stdin, SQL only as operands: sqlite3 as a run uses it.
ALLOWED = [
    'sqlite3 :memory: "select 1"',
    "sqlite3 db.sqlite .tables",
    "sqlite3 db.sqlite .schema",
    "sqlite3 -readonly -json db.sqlite 'select name from sqlite_master;'",
    "sqlite3 -separator '|' db.sqlite 'select 1, 2;'",
    "sqlite3 db.sqlite '.mode list' '.separator |' 'select 1, 2;'",
    "sqlite3 db.sqlite 'select count(*) from credits;'",
    "sqlite3 -version",
    "sqlite3 --help",
    "sqlite3 db.sqlite 'select 1;' > out.txt",
]


@pytest.fixture
def vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    v = tmp_path / "vault"
    (v / "knowledge-base" / "people").mkdir(parents=True)
    (v / NOTE).write_text("synthetic\n")
    (v / "scout-config.yaml").write_text("user: {}\n")
    monkeypatch.setenv("SCOUT_DATA_DIR", str(v))
    return v


def _run(vault: Path, command: str, env: dict[str, str] = RUN):
    return gate.run(stdin=_payload("Bash", {"command": command}, vault), env=env)


@pytest.mark.parametrize("command", MUST_DENY)
def test_sqlite3_taking_commands_the_gate_cant_check_is_denied(vault: Path, command: str) -> None:
    reason = _denied(_run(vault, command))
    assert "sqlite3" in reason, reason


@pytest.mark.parametrize("command", MUST_DENY[:3])
def test_the_forms_that_read_a_note_are_denied_by_the_sqlite3_rule(vault: Path, command: str) -> None:
    assert SQLITE_UNCHECKED in _denied(_run(vault, command))


@pytest.mark.parametrize("command", ALLOWED)
def test_sqlite3_with_sql_operands_only_is_allowed(vault: Path, command: str) -> None:
    assert _run(vault, command) is None


def test_the_deny_says_how_to_run_it(vault: Path) -> None:
    reason = _denied(_run(vault, "sqlite3 db.sqlite"))
    assert SQLITE_UNCHECKED in reason and "plain arguments" in reason


def test_outside_a_scheduled_run_sqlite3_is_not_judged(vault: Path) -> None:
    assert _run(vault, MUST_DENY[0], env={}) is None


@pytest.mark.parametrize(
    ("text", "runs"),
    [
        (".sh x", True),
        (".s", True),
        (".shellx", False),  # no dot-command: sqlite3 says so and runs nothing
        (".schema", False),
        (".separator |", False),
        (".mode list", False),
        (".nullvalue |", False),
        (".output out.txt", False),
        (".once -x", True),
        (".once --bom out.csv", False),
        (".import data.csv t", False),
        ("  .read x", True),
        ("select 1 || 2;", False),
        ("select * from t where credit > 0;", False),
        ("select edit('x');", True),
    ],
)
def test_what_sqlite3_text_runs(text: str, runs: bool) -> None:
    assert _sqlite_runs(text) is runs


def test_the_database_name_is_no_sql() -> None:
    assert _sqlite_runs("edit.db", sql=False) is False
    assert _sqlite_runs(".shell", sql=False) is True
