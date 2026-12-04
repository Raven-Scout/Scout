"""Round 3 of #824's replay: what a run does with a KB note that the command doesn't show is recorded, not denied
("record now, fix later"); a copy out the gate can show is still denied.

- A KB note handed to a run's own script (outside the vault and the plugin) is recorded as `script_kb_operand`, the
  script as `program_path:run_script`; DENY_UNRESOLVED_READS or DENY_INTERPRETER_KB_EDITS denies it. A script in
  the KB, the vault or the plugin given a KB note is judged as before.
- A script of Scout's own run under a plain runner (`timeout`, `nice`, `time`) is run bare; one run after
  the vault's own script in the same command is still trusted, and recorded.
- A program that writes to its several operands edits them when all are KB notes, and copies out when one isn't; a
  path it builds alongside an edit is recorded as unplaced, unless its folder is spelled outside the KB.
- The once-per-run dedupe store follows SCOUT_STATE_DIR, is protected there, and is never kept in the vault.
"""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest

from scout.hooks import kb_read_gate as gate
from tests.unit.test_hooks_kb_read_gate import RUN, _denied
from tests.unit.test_kb_read_gate_scripts_and_text import PARSER, SHARDS, _categories, _events, _run
from tests.unit.test_kb_read_gate_scripts_and_text import home as home  # noqa: PLC0414 - the fixture


@pytest.fixture
def scratch(home: Path) -> Path:
    """A run's own script, outside the vault and the plugin, that doesn't read its operands in its text (one that does
    is judged as the program it is: test_kb_read_gate_round4)."""
    path = home / "scratch" / "tool.py"
    path.parent.mkdir()
    path.write_text("import sys\nprint(len(sys.argv))\n")
    return path


def _edits(home: Path) -> list[dict]:
    return [r["payload"] for r in _events(home) if r["kind"] == "kb_read_gate.kb_edit"]


# ----- a run's own script handed a KB note -------------------------------------------------------------------


@pytest.mark.parametrize(
    "form",
    [
        "python3 {s} knowledge-base/a.md",
        "python3 {s} knowledge-base/a.md knowledge-base/b.md",
        "python3 {s} knowledge-base/a.md --limit 3 2>/dev/null | head -5",
        "for f in knowledge-base/a.md knowledge-base/b.md; do python3 {s} $f; done",
    ],
)
def test_a_runs_own_script_given_a_kb_note_is_recorded(home: Path, scratch: Path, form: str) -> None:
    assert _run(home, form.format(s=scratch)) is None, form
    assert ["program_path:run_script", "script_kb_operand"] in _categories(home)


@pytest.mark.parametrize("switch", ["DENY_UNRESOLVED_READS", "DENY_INTERPRETER_KB_EDITS"])
def test_a_switch_denies_a_runs_own_script_given_a_kb_note(
    home: Path, scratch: Path, switch: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(gate, switch, True)
    assert "knowledge-base/" in _denied(_run(home, f"python3 {scratch} knowledge-base/a.md"))


def test_a_runs_own_script_given_no_kb_note_records_only_the_script(home: Path, scratch: Path) -> None:
    assert _run(home, f"python3 {scratch} docs/a.md") is None
    assert _categories(home) == [["program_path:run_script"]]


@pytest.mark.parametrize(
    "command",
    [
        "python3 scripts/mine.py knowledge-base/a.md",  # the vault's own script
        "python3 knowledge-base/x.py knowledge-base/a.md",  # a script in the KB
        f"python3 -X importtime {SHARDS} knowledge-base/a.md",  # Scout's own, not run bare
    ],
)
def test_a_script_in_the_vault_given_a_kb_note_is_still_denied(home: Path, command: str) -> None:
    (home / "Vault/knowledge-base/x.py").write_text("print(1)\n")
    assert "knowledge-base/" in _denied(_run(home, command)), command


def test_a_runs_own_script_that_is_a_link_into_the_vault_is_the_vaults(home: Path) -> None:
    link = home / "scratch.py"
    link.symlink_to(home / "Vault/scripts/mine.py")
    assert "knowledge-base/" in _denied(_run(home, f"python3 {link} knowledge-base/a.md"))


# ----- Scout's own script under a runner, or after the vault's own script ----------------------------------------


@pytest.mark.parametrize(
    "command",
    [
        f"timeout 60 python3 {PARSER} knowledge-base/a.md",
        f"timeout -s KILL 5s python3 {PARSER} knowledge-base/a.md",
        f"timeout --preserve-status -k 2 30 python3 {PARSER} knowledge-base/a.md",
        f"nice -n 5 python3 {PARSER} knowledge-base/a.md",
    ],
)
def test_scouts_script_under_a_plain_runner_is_trusted(home: Path, command: str) -> None:
    assert _run(home, command) is None, command
    assert _categories(home) == [["program_path:trusted_script"]]


@pytest.mark.parametrize(
    "command",
    [
        f"timeout 60 env PYTHONPATH=docs python3 {PARSER} knowledge-base/a.md",
        f"nice uv run python3 {PARSER} knowledge-base/a.md",
    ],
)
def test_scouts_script_under_anything_else_is_not_trusted(home: Path, command: str) -> None:
    assert "knowledge-base/" in _denied(_run(home, command)), command


def test_scouts_script_under_a_runner_option_the_gate_cant_read_is_denied(home: Path) -> None:
    # The run gate's write judge speaks first: it can't tell what a wrapper with an unknown option writes (#855).
    _denied(_run(home, f"timeout --weird 60 python3 {PARSER} knowledge-base/a.md"))


def test_scouts_script_after_the_vaults_own_script_is_trusted_and_recorded(home: Path) -> None:
    assert _run(home, f"python3 scripts/mine.py; timeout 60 python3 {PARSER} knowledge-base/a.md") is None
    [cats] = _categories(home)
    assert {"program_path:trusted_after_vault_script", "program_path:vault_script"} <= set(cats)


def test_the_switch_denies_scouts_script_after_the_vaults_own(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gate, "DENY_UNRESOLVED_READS", True)
    assert _run(home, f"python3 scripts/mine.py; python3 {PARSER} knowledge-base/a.md") is not None


@pytest.mark.parametrize(
    "command",
    [
        f"python3 scripts/mine.py > knowledge-base/ontology/json.py; python3 {PARSER} knowledge-base/a.md",
        f"python3 scripts/mine.py > {PARSER}; python3 {PARSER} knowledge-base/a.md",
        f"PYTHONPATH=docs python3 scripts/mine.py; python3 {PARSER} knowledge-base/a.md",
    ],
)
def test_after_a_vault_script_that_may_change_scouts_its_trust_is_gone(home: Path, command: str) -> None:
    assert _run(home, command) is not None, command


# ----- a program writing to its operands, or to a path it builds -----------------------------------------------

ARGV_EDIT = (
    "python3 - knowledge-base/a.md knowledge-base/b.md <<'EOF'\nimport sys\n"
    "p = sys.argv[1]\nq = sys.argv[2]\ns = open(p).read()\nopen(q, 'w').write(s.replace('x', 'y'))\nEOF"
)


def test_a_program_rewriting_its_kb_operands_is_an_edit(home: Path) -> None:
    assert _run(home, ARGV_EDIT) is None
    assert _edits(home) == [
        {"mode": "morning-briefing", "targets": 2, "non_kb_targets": 0, "unplaced_targets": 0, "prints": 0}
    ]


def test_a_program_writing_to_one_of_a_kb_note_and_another_file_copies_out(home: Path) -> None:
    command = ARGV_EDIT.replace("knowledge-base/b.md", "docs/out.md")
    assert "knowledge-base/" in _denied(_run(home, command))


EDIT_AND_BUILT = (
    'python3 -c \'p = "knowledge-base/a.md"; s = open(p).read(); open(p, "w").write(s.replace("x", "y")); '
    'open("{folder}" + s.split()[0], "w").close()\''
)


def test_an_edit_that_also_writes_a_path_it_builds_in_the_kb_is_recorded_unplaced(home: Path) -> None:
    assert _run(home, EDIT_AND_BUILT.format(folder="knowledge-base/")) is None
    [edit] = _edits(home)
    assert edit["unplaced_targets"] == 1 and edit["targets"] >= 1


@pytest.mark.parametrize("folder", ["docs/", "/tmp/", "knowledge-base/../docs/"])
def test_an_edit_that_also_writes_a_path_it_builds_outside_the_kb_copies_out(home: Path, folder: str) -> None:
    assert "knowledge-base/" in _denied(_run(home, EDIT_AND_BUILT.format(folder=folder))), folder


def test_a_kb_read_written_only_to_a_path_it_builds_is_still_a_copy_out(home: Path) -> None:
    command = 'python3 -c \'s = open("knowledge-base/a.md").read(); open(chr(120) + "y", "w").write(s)\''
    assert "knowledge-base/" in _denied(_run(home, command))


def test_the_switch_denies_an_edit_with_a_path_it_builds(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gate, "DENY_INTERPRETER_KB_EDITS", True)
    assert _run(home, EDIT_AND_BUILT.format(folder="knowledge-base/")) is not None


# ----- the dedupe store and SCOUT_STATE_DIR ---------------------------------------------------------------------


def _run_env(home: Path, command: str, extra: dict[str, str], *, run: str = "s1"):
    body = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(home / "Vault"), "session_id": run}
    return gate.run(stdin=io.StringIO(json.dumps(body)), env={**RUN, "HOME": str(home), **extra})


def test_the_dedupe_store_follows_scout_state_dir(home: Path, tmp_path: Path) -> None:
    state = tmp_path / "state"
    for _ in range(2):
        assert _run_env(home, "python3 scripts/mine.py", {"SCOUT_STATE_DIR": str(state)}) is None
    assert (state / "scout-kb-read-gate-scripts.json").is_file()
    assert not (home / ".local/state/scout/scout-kb-read-gate-scripts.json").exists()
    assert _categories(home) == [["program_path:vault_script"]]  # once per run, as at home


def test_a_run_cant_write_the_store_in_scout_state_dir(home: Path, tmp_path: Path) -> None:
    store = tmp_path / "state" / "scout-kb-read-gate-scripts.json"
    body = {
        "tool_name": "Write",
        "tool_input": {"file_path": str(store), "content": "{}"},
        "cwd": str(home / "Vault"),
        "session_id": "s1",
    }
    env = {**RUN, "HOME": str(home), "SCOUT_STATE_DIR": str(store.parent)}
    assert gate.run(stdin=io.StringIO(json.dumps(body)), env=env) is not None


def test_a_store_in_the_vault_is_never_kept(home: Path) -> None:
    state = home / "Vault" / "docs"
    for _ in range(2):
        assert _run_env(home, "python3 scripts/mine.py", {"SCOUT_STATE_DIR": str(state)}) is None
    assert not (state / "scout-kb-read-gate-scripts.json").exists()
    assert _categories(home) == [["program_path:vault_script"]] * 2  # recorded every time instead


def test_a_relative_scout_state_dir_is_ignored(home: Path) -> None:
    assert _run_env(home, "python3 scripts/mine.py", {"SCOUT_STATE_DIR": "state"}) is None
    assert (home / ".local/state/scout/scout-kb-read-gate-scripts.json").is_file()
