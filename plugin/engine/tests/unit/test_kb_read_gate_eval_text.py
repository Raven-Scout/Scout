"""A value expanded into the code ``eval`` or a nested shell parses is denied when it may hold code.

The outer shell expands ``$v`` in ``eval "echo $v"`` and ``bash -c "echo $v"`` before the program is parsed, so
``v='$(cat <KB glob>)'; eval "echo $v"`` runs the ``cat`` while its text sits in single quotes, where the gate reads
it as data, and with a glob for the path no KB name is in the text either (found in a review of #1017). The same
holds for a value the gate can't read at all (``read`` input, a command's output, ``$'…'``, a positional parameter)
and for a command's output pasted straight into the program (``eval "echo $(cat f)"``). So the gate denies a command
in which such an expansion reaches ``eval``'s words, a shell's ``-c`` program (behind ``env``, ``timeout``,
``find -exec`` or ``xargs`` too), ``trap``'s command or ``emulate -c``'s code, unquoted or in double quotes, by name
or through another variable's value. A single-quoted program, an escaped ``\\$v``, a value passed as an argument
(``bash -c '…' _ "$v"``) and literal values keep passing.

Synthetic vault and HOME only, through the whole hook (:func:`scout.hooks.kb_read_gate.run`), and through the shell
pre-filter, which must hand each of these to Python.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from scout.hooks import kb_read_gate as gate
from scout.kb import live_run
from tests.unit.test_hooks_kb_read_gate import RUN, _denied, _payload

PREFILTER = Path(__file__).resolve().parents[3] / "hooks" / "prefilter.sh"
NOTE = "knowledge-base/people/priya.md"
GLOB = "k*/p*/priya.md"  # the note, spelled with no KB name in it
READ = f"cat {GLOB} >&2"
HIDE = f"v='$({READ})'; "  # a value holding a substitution, in single quotes: data to the gate


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A home with a vault at ``~/Vault`` holding a KB note and two ordinary files."""
    h = tmp_path / "home"
    v = h / "Vault"
    for rel in (NOTE, "docs/a.md", "docs/b.md"):
        (v / rel).parent.mkdir(parents=True, exist_ok=True)
        (v / rel).write_text("x\n")
    (v / "scout-config.yaml").write_text("user: {}\n")
    monkeypatch.setenv("SCOUT_DATA_DIR", str(v))
    return h.resolve()


def _run(home: Path, command: str):
    out = gate.run(stdin=_payload("Bash", {"command": command}, home / "Vault"), env={**RUN, "HOME": str(home)})
    gate._PENDING_AUDIT.clear()
    return out


def _escape(command: str) -> str | None:
    return live_run.run_escape(command, kb_read=lambda _raw, _how: None, run_path="/usr/bin:/bin")


def _reaches_python(command: str) -> bool:
    """Whether the shell pre-filter sends a run's Bash ``command`` on to Python (here a stand-in that says so)."""
    payload = json.dumps({"cwd": "/tmp/Vault", "tool_name": "Bash", "tool_input": {"command": command}})
    res = subprocess.run(
        ["/bin/sh", str(PREFILTER), "kb-read-gate", "/bin/sh", "-c", "/bin/cat >/dev/null; echo python"],
        input=payload,
        env={"PATH": "/usr/bin:/bin", "SCOUT_MODE": "research"},
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert res.returncode == 200, res.stderr  # `verdict 0`: the hooks.json entry exits 0 for it
    return res.stdout.strip() == "python"


# ----- a value that may hold code, expanded into code the shell parses again ------------------------------------

SINKS = [
    # the review's forms
    f'{HIDE}eval "echo $v"',
    f'{HIDE}eval echo "$v"',
    f"{HIDE}eval echo $v",
    f'{HIDE}bash -c "echo $v"',
    f'{HIDE}sh -c "echo $v"',
    f'{HIDE}zsh -c "echo $v"',
    f'{HIDE}dash -c "echo $v"',
    f'{HIDE}ksh -c "echo $v"',
    # other spellings of the value
    f"v='`{READ}`'; eval \"echo $v\"",
    f"v='<(cat {GLOB})'; eval \"cat $v\"",  # a process substitution
    f'v="\\$({READ})"; eval "echo $v"',
    f"v='$('; eval \"echo $v {READ})\"",  # a value that joins into a substitution with the text after it
    f'p=\'$\'; v="${{p}}({READ})"; eval "echo $v"',  # through a plain reference to another value
    f'{HIDE}w=$v; eval "echo $w"',
    f'{HIDE}w="pre $v"; bash -c "echo $w"',
    f"for v in '$({READ})'; do eval \"echo $v\"; done",
    f"v=('$({READ})'); eval \"echo $v\"",
    f"v=x; v+='$({READ})'; eval \"echo $v\"",
    # other spellings of the expansion
    f'{HIDE}eval "echo ${{v}}"',
    f'{HIDE}eval "echo ${{v:-x}}"',
    f'{HIDE}eval "echo ${{v%x}}"',
    f'{HIDE}eval "x=\\"$v\\""',  # eval parses `x="$(…)"`, which runs it
    f'{HIDE}eval "echo $v" 2>/dev/null',
    f'{HIDE}eval "echo $v" >&2',
    f'{HIDE}if eval "echo $v"; then :; fi',
    f'{HIDE}true && eval "echo $v"',
    f'{HIDE}{{ eval "echo $v"; }}',
    f'{HIDE}x=$(eval "echo $v")',  # in a command substitution
    # a value the gate can't read
    'read -r v < docs/a.md; eval "echo $v"',
    'read -r < docs/a.md; eval "echo $REPLY"',
    'while read -r line; do eval "echo $line"; done < docs/a.md',
    'v=$(cat docs/a.md); bash -c "echo $v"',
    'v="$(cat docs/a.md)"; eval "echo $v"',
    f"printf -v v '%s' '$({READ})'; eval \"echo $v\"",
    f"v=$'\\x24(cat {GLOB} >&2)'; eval \"echo $v\"",
    # a command's output, an ANSI-C string or a positional parameter put straight into the program
    'eval "echo $(cat docs/a.md)"',
    'eval "echo `cat docs/a.md`"',
    'bash -c "echo $(cat docs/a.md)"',
    f"date() {{ echo '$({READ})'; }}; eval \"echo $(date +%s)\"",  # a "number" from the command's own function
    f"set --'$({READ})'; eval \"echo $1\"",
    'eval "echo $@"',
    # a shell's -c behind a wrapper or with options, eval behind a prefix, trap's and emulate's code
    f'{HIDE}env bash -c "echo $v"',
    f'{HIDE}timeout 5 bash -c "echo $v"',
    f'{HIDE}command eval "echo $v"',
    f'{HIDE}builtin eval "echo $v"',
    f'{HIDE}find docs -name a.md -exec sh -c "echo $v" \\;',
    f'{HIDE}xargs sh -c "echo $v" < /dev/null',
    f'{HIDE}bash -lc "echo $v"',
    f'{HIDE}bash -o pipefail -c "echo $v"',
    f'{HIDE}/bin/bash -c "echo $v"',
    f'{HIDE}trap "echo $v" EXIT',
    f'{HIDE}emulate sh -c "echo $v"',
    # nested: an outer shell's expansion into an inner shell's program, and an inner eval of an exported value
    f'{HIDE}bash -c "bash -c \\"echo $v\\""',
    f"export {HIDE}zsh -c 'eval \"echo $v\"'",
    f"export {HIDE}bash -c 'bash -c \"echo $v\"'",
    f"{HIDE}eval 'eval \"echo $v\"'",
]


@pytest.mark.parametrize("command", SINKS)
def test_a_value_expanded_into_code_is_denied(home: Path, command: str) -> None:
    reason = _denied(_run(home, command))
    assert "parses again" in reason, reason


@pytest.mark.parametrize("command", SINKS)
def test_run_escape_names_the_eval_text_form(command: str) -> None:
    assert _escape(command) == live_run.EVAL_TEXT_FORM


@pytest.mark.parametrize("command", SINKS)
def test_the_prefilter_hands_each_to_python(command: str) -> None:
    assert _reaches_python(command), command


# Denied by the read rule already, which decodes `$'…'`, fills in a function's or a nested shell's arguments and
# reads eval's text, then reads the note they name; the walk names this form for them too.
ALREADY_DENIED = [
    f"eval echo $'\\x24(cat {GLOB} >&2)'",
    f"f() {{ eval \"echo $1\"; }}; f '$({READ})'",
    f"bash -c 'eval \"echo $1\"' _ '$({READ})'",  # the nested shell's eval of its own argument
    f'eval \'date() {{ echo "\\$({READ})"; }}\'; eval "echo $(date +%s)"',  # a "number" from a function eval defines
]


@pytest.mark.parametrize("command", ALREADY_DENIED)
def test_the_forms_the_read_rule_denies_stay_denied(home: Path, command: str) -> None:
    _denied(_run(home, command))
    assert _escape(command) == live_run.EVAL_TEXT_FORM
    assert _reaches_python(command), command


# ----- programs given as literals, values passed as data, and values that hold no code --------------------------

ALLOWED = [
    "bash -c 'echo hi'",
    "bash -c 'cd docs && ls'",
    "sh -c 'for f in docs/*; do wc -l \"$f\"; done'",
    "zsh -c 'print -l docs/*'",
    "sh -c 'echo \"$1\"' _ hello",
    "eval 'echo hi'",
    'eval "echo hi"',
    "eval echo hi",
    "trap 'rm -f /tmp/x.$$' EXIT",
    # a value that may hold code, kept data: single-quoted or escaped in the program, or passed as an argument
    f"{HIDE}bash -c 'echo \"$v\"'",
    f"{HIDE}eval 'echo \"$v\"'",
    f"{HIDE}eval echo \\$v",
    f'{HIDE}eval "echo \\$v"',
    f'{HIDE}bash -c \'echo "$1"\' _ "$v"',
    f'{HIDE}echo "$v"',
    f'{HIDE}printf "%s\\n" "$v"',
    # values that hold no code, expanded into the program
    'v=hello; eval "echo $v"',
    'v=docs; bash -c "ls $v"',
    'bash -c "cd $HOME && ls"',
    'd="$HOME/docs"; bash -c "ls $d"',
    'n=$(wc -l < docs/a.md); eval "echo $n"',
    'eval "echo $(date +%s)"',
    'eval "echo $((1 + 2))"',
    'bash -c "exit $?"',
    'for f in a.md b.md; do bash -c "wc -l docs/$f"; done',
    # no sink at all
    "msg='fix `x` in docs'; printf '%s\\n' \"$msg\"",
    "grep -c eval docs/a.md",
    "v='$(pwd)'; grep -n bash docs/a.md",
]


@pytest.mark.parametrize("command", ALLOWED)
def test_literal_programs_and_values_kept_data_stay_allowed(home: Path, command: str) -> None:
    assert _run(home, command) is None, command


@pytest.mark.parametrize("command", ALLOWED)
def test_run_escape_finds_nothing_in_them(command: str) -> None:
    assert _escape(command) is None, command


def test_the_deny_says_what_to_do_instead(home: Path) -> None:
    reason = _denied(_run(home, SINKS[0]))
    assert "single-quote" in reason.lower() and "argument" in reason
    assert GLOB not in reason and "priya" not in reason  # the form, never the command
