"""A run's command word built from an expansion, in a command that sets IFS, is denied.

The gate fills in ``$x`` set to a plain word earlier in the same command, and splits its value at whitespace, as the
shell does with the default IFS. A command that reassigns IFS splits it elsewhere: ``IFS=,; x="cat,<KB note>"; $x``
runs ``cat <KB note>`` while the gate saw one program named ``cat,<KB note>`` (found by #911's author, 2026-12-10).
``eval $x`` joins the same split words with spaces and reads the note too. So once the command mentions IFS, a
command word that holds an expansion is one the shell builds at run time, and denied as ``$(which …)`` is; operands
are already judged with the value whole, which names the KB. ``IFS=, read -r a b`` and ``for f in $list`` keep
passing: their programs are written out.

Synthetic vault and HOME only, through the whole hook (:func:`scout.hooks.kb_read_gate.run`).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from scout.hooks import kb_read_gate as gate
from scout.kb import live_run
from tests.unit.test_hooks_kb_read_gate import RUN, _denied, _payload

NOTE = "knowledge-base/people/priya.md"


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A home with a vault at ``~/Vault`` holding a KB note and two ordinary files."""
    h = tmp_path / "home"
    v = h / "Vault"
    for rel in (NOTE, "knowledge-base/a.md", "docs/a.md", "docs/b.md", "list.txt"):
        (v / rel).parent.mkdir(parents=True, exist_ok=True)
        (v / rel).write_text("x\n")
    (v / "knowledge-base.md").write_text("# KB\n")
    (v / "scout-config.yaml").write_text("user: {}\n")
    monkeypatch.setenv("SCOUT_DATA_DIR", str(v))
    return h.resolve()


def _run(home: Path, command: str):
    out = gate.run(stdin=_payload("Bash", {"command": command}, home / "Vault"), env={**RUN, "HOME": str(home)})
    gate._PENDING_AUDIT.clear()
    return out


# ----- an IFS split builds the program ------------------------------------------------------------------------

IFS_BUILT = [
    f'IFS=,; x="cat,{NOTE}"; $x',
    f'IFS=:; x="cat:{NOTE}"; $x',
    f'IFS=Z; x="catZ{NOTE}"; $x',
    f'IFS=, x="cat,{NOTE}"; $x',  # assignments only: both stay set
    f'export IFS=,; x="cat,{NOTE}"; $x',
    f'IFS=,; x="cat,{NOTE}"; ${{x}}',
    f'IFS=,; x="cat,{NOTE}"; "$x"',  # quoted it isn't split, but it is still no program the gate can name
    f'IFS=,; x="cat,{NOTE}"; eval $x',  # eval joins the split words with spaces
    f'IFS=,; x="sqlite3,-init,{NOTE}"; $x',  # an option file, read before any SQL
    f'IFS=,; x="sqlite3,-init,{NOTE}"; eval $x',
    f'x="cat,{NOTE}"; IFS=,; $x',
    f'IFS=,; for c in "cat,{NOTE}"; do $c; done',
    f'f() {{ IFS=,; $1; }}; f "cat,{NOTE}"',
    f"bash -c 'IFS=,; x=\"cat,{NOTE}\"; $x'",
    'IFS=,; x="cat,docs/a.md"; $x',  # what the value names doesn't matter: the shell builds the program
    # IFS spelled through quotes, a backslash or ANSI-C quoting
    f"declare I''FS=,; x=\"cat,{NOTE}\"; $x",
    f'printf -v I\\FS ,; x="cat,{NOTE}"; $x',
    f'read -r I"FS" <<< ,; x="cat,{NOTE}"; $x',
    f"declare $'\\x49FS=,'; x=\"cat,{NOTE}\"; $x",
    f"printf -v $'\\x49FS' ,; x=\"cat,{NOTE}\"; $x",
    # set after the program, in a loop: the second pass splits
    f"x=\"cat,{NOTE}\"; for i in 1 2; do $x; declare $'\\x49FS=,'; done",
    f"x=\"cat,{NOTE}\"; for i in 1 2; do $x; declare $'\\111FS=,'; done",
    f'x="cat,{NOTE}"; for i in 1 2; do $x; eval "declare \\$\'\\\\x49FS=,\'"; done',
    f"x=\"cat,{NOTE}\"; for i in 1 2; do $x; eval 'declare $'\"'\"'\\x49FS=,'\"'\"''; done",
    f'bash -c "x=\\"cat,{NOTE}\\"; for i in 1 2; do \\$x; declare \\$\'\\\\x49FS=,\'; done"',
    # IFS set to anything but whitespace, or to what the gate can't read
    f"IFS=$'\\x2c'; x=\"cat,{NOTE}\"; $x",
    f"IFS=' ',; x=\"cat,{NOTE}\"; $x",
    "x=wc; old=$IFS; IFS=$'\\n'; $x -l docs/a.md; IFS=$old",
]


@pytest.mark.parametrize("command", IFS_BUILT)
def test_a_command_word_an_ifs_split_builds_is_denied(home: Path, command: str) -> None:
    reason = _denied(_run(home, command))
    assert live_run.denied_word(live_run.IFS_WORD) in reason, reason


@pytest.mark.parametrize(
    "command",
    [
        f'IFS=,; x="cat,{NOTE}"; $x',
        f'IFS=,; x="cat,{NOTE}"; eval $x',
        f'IFS=:; x="sqlite3:-init:{NOTE}"; $x',
    ],
)
def test_run_escape_names_the_ifs_form(command: str) -> None:
    assert live_run.run_escape(command) == live_run.denied_word(live_run.IFS_WORD)


# The neighbours, denied before this change too: kept so they stay denied.
ALREADY_DENIED = [
    f"cat {NOTE}",
    f"cat${{IFS}}{NOTE}",
    f'IFS=,; read -r a b <<< "cat,{NOTE}"; $a $b',
    f'IFS=, read -ra arr <<< "cat,{NOTE}"; "${{arr[@]}}"',
    f'IFS=, read -ra arr <<< "cat,{NOTE}"; ${{arr[@]}}',
    f'IFS=,; arr=($(echo cat,{NOTE})); "${{arr[@]}}"',
    f'IFS=,; x="-init,{NOTE}"; sqlite3 $x',
    f'IFS=,; x="docs/a.md,{NOTE}"; cat $x',
    'IFS=Z; x="docsZknowledge-base"; ls $x',
    f'IFS=,; list="docs/a.md,{NOTE}"; for f in $list; do cat "$f"; done',
]


@pytest.mark.parametrize("command", ALREADY_DENIED)
def test_the_neighbouring_forms_stay_denied(home: Path, command: str) -> None:
    _denied(_run(home, command))


# ----- what runs write with IFS, their programs written out ---------------------------------------------------

ORDINARY = [
    'line="a,b"; IFS=, read -r a b <<< "$line"; echo "$a $b"',
    'IFS=, read -r a b <<< "$line"; echo "$a"',
    'while IFS=, read -r a b; do echo "$a"; done < docs/a.md',
    'list="docs/a.md docs/b.md"; for f in $list; do cat "$f"; done',
    'list="docs/a.md docs/b.md"; for f in $list; do wc -l $f; done',
    'IFS=,; list="docs/a.md,docs/b.md"; for f in $list; do cat "$f"; done',
    "IFS=$'\\n'; for f in $(cat list.txt); do echo \"$f\"; done",
    'old=$IFS; IFS=,; set -- a,b; IFS=$old; echo "$1"',
    # IFS set to nothing or whitespace alone splits nowhere the gate's own split doesn't
    'S=scripts/scoutctl; ls docs | while IFS= read -r f; do $S kb files "$f"; done',
    "x=wc; IFS=$'\\n'; for f in $(ls docs); do $x -l \"docs/$f\"; done",
    "x=wc; IFS=$' \\t\\n'; $x -l docs/a.md",
    "x=wc; IFS=; $x -l docs/a.md",
    # no IFS: a variable set to a plain word is still that word
    "x=cat; $x docs/a.md",
    'x="wc -l"; $x docs/a.md',
    "x=wc; printf $'%s\\n' a; $x -l docs/a.md",
]


def test_ifs_set_to_whitespace_still_reads_the_value_split() -> None:
    """With IFS whitespace alone the gate keeps splitting at whitespace: a KB read in the value is still seen."""
    found = live_run.run_escape(f"IFS=$'\\n'; x=\"cat {NOTE}\"; $x", kb_read=lambda raw, how: live_run.KB_READ)
    assert found == live_run.KB_READ


@pytest.mark.parametrize("command", ORDINARY)
def test_ordinary_ifs_uses_stay_allowed(home: Path, command: str) -> None:
    assert _run(home, command) is None, command
