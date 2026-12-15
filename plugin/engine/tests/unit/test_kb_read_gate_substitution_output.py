"""A command that reads what ``$(scoutctl kb files)`` prints reads notes, wherever the substitution ends.

``raw_read`` takes such a substitution for KB paths. It ends one where ``live_run`` does, so a ``)`` before its last
one (a ``case`` pattern's, a quoted one, a ``${…}``'s) hides no ``scoutctl kb`` after it.

Each form the gate must deny is run in the real zsh too, with a stand-in ``scoutctl`` that prints a made-up note's
path. Synthetic vault only.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from scout.hooks import kb_read_gate as gate
from scout.kb import raw_read
from tests.unit.test_hooks_kb_read_gate import RUN, _denied, _payload

_RUN_SETOPTS = "setopt NO_EXTENDED_GLOB NO_BARE_GLOB_QUAL NO_BRACE_CCL NO_MAGIC_EQUAL_SUBST NO_RC_QUOTES NO_EQUALS"
_STAND_IN = "stand-in note text"
_NOTE = "knowledge-base/people/sam.md"

LISTERS = ["scoutctl kb files", "scripts/scoutctl kb files", "scoutctl kb search -l stand"]
# What runs the lister, with a `)` before the substitution's last one.
BODIES = [
    "true; {}",
    "case 1 in 1) true;; esac; {}",
    "case 1 in 1) {};; esac",
    "case 1 in (1) {};; esac",
    ": ${{z:-)}}; {}",
    ": ')'; {}",
    ': ")"; {}',
    ": \\); {}",
    ": # it's )\n{}",
    ": $(case 1 in 1) true;; esac); {}",
]
USES = [
    "cat {}",
    'cat "{}"',
    "head -5 {}",
    'for f in {}; do cat "$f"; done',
    "echo {} | xargs cat",
    "x={}; cat $x",
]
MUST_DENY = [use.format(f"$({body.format(LISTERS[0])})") for use in USES for body in BODIES]
MUST_DENY += [f"cat $({body.format(lister)})" for lister in LISTERS[1:] for body in BODIES]
MUST_DENY += [use.format(f"`{body.format(LISTERS[0])}`") for use in USES for body in BODIES if "$(" not in body]
MUST_PASS = [
    'scoutctl kb read "$(scoutctl kb files | head -1)"',
    "x=$(scoutctl kb search -l foo)",
    'echo "$(scoutctl kb files)"',
    'for f in $(scoutctl kb files); do scoutctl kb read "$f"; done',
    "echo $(case 1 in 1) true;; esac)",
    "echo $(case 1 in 1) scoutctl kb files;; esac)",
    "echo $(: ')'; scoutctl kb files)",
    "echo `scoutctl kb files`",
    "cat $(case 1 in 1) echo docs/a.md;; esac); scoutctl kb files",
    "cat $(echo docs/a.md)",
    "n=$(scoutctl kb files | wc -l); echo $n",
]


@pytest.fixture
def vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    v = tmp_path / "vault"
    (v / "knowledge-base" / "people").mkdir(parents=True)
    (v / _NOTE).write_text(f"{_STAND_IN}\n")
    (v / "docs").mkdir()
    (v / "docs" / "a.md").write_text("plain\n")
    (v / "scripts").mkdir()
    (v / "scripts" / "scoutctl").write_text(f"#!/bin/sh\necho {_NOTE}\n")
    (v / "scripts" / "scoutctl").chmod(0o755)
    (v / "scout-config.yaml").write_text("user: {}\n")
    monkeypatch.setenv("SCOUT_DATA_DIR", str(v))
    return v


def _run(vault: Path, command: str):
    return gate.run(stdin=_payload("Bash", {"command": command}, vault), env=RUN)


@pytest.mark.parametrize("command", MUST_DENY)
def test_a_read_of_what_scoutctl_prints_is_denied(vault: Path, command: str) -> None:
    assert _denied(_run(vault, command))


@pytest.mark.parametrize("command", MUST_PASS)
def test_an_ordinary_use_of_scoutctl_stays_allowed(vault: Path, command: str) -> None:
    assert _run(vault, command) is None


@pytest.mark.parametrize("command", MUST_DENY)
def test_each_form_prints_the_note_in_the_real_shell(vault: Path, command: str) -> None:
    if shutil.which("zsh") is None:
        pytest.skip("needs zsh")
    argv = ["zsh", "-f", "-c", f'{_RUN_SETOPTS}\neval "$1"', "zsh", command]
    env = {"PATH": f"{vault / 'scripts'}:/usr/bin:/bin"}
    done = subprocess.run(
        argv, cwd=vault, env=env, capture_output=True, text=True, timeout=30, check=False, stdin=subprocess.DEVNULL
    )
    assert _STAND_IN in done.stdout, done.stderr


def test_a_substitution_with_no_clear_end_may_print_kb_paths() -> None:
    """Judged without live_run's walk, which refuses the command outright."""
    command = "x=$(case 1 of 1) true; scoutctl kb files; cat $x"
    assert raw_read._with_kb_paths(command) == f"x= {raw_read._KB_PATHS} case 1 of 1) true; scoutctl kb files; cat $x"
    assert raw_read._with_kb_paths("cat $(case 1 of 1) true") == "cat $(case 1 of 1) true"
