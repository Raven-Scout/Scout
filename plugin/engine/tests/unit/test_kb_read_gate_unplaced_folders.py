"""kb-read-gate judges reads from a folder it can't place, and scripts named by where they climb to.

- A folder the shell builds (``x=$(pwd); cd "$x/knowledge-base"``, ``cd "$(pwd)/knowledge-base/projects"``,
  ``cd "$(echo knowledge-base/projects)"``, ``cd ~/"$x"``), one on the directory stack (``cd ~-``, ``pushd +1``
  after a rotation) or ``cd -`` with an ``$OLDPWD`` the gate doesn't know may be any folder: a relative read from
  it reads the KB when some KB path ends with what it names (``cat projects/n.md``, ``cat n.md``), in the
  command and in the code it runs (``| sh``, ``| eval sh``, ``| (true; sh)``, ``sh <<<``, a function's body).
- A shell's script word is placed before it is matched against stdin and the devices: relative to the folder
  the shell is in (``cd /dev && bash stdin``, ``cd /dev/fd && bash 0``), from ``~``, ``~-`` and ``$HOME``, and
  with ``..`` steps that may climb to ``/`` (``bash ../../…/dev/stdin``, ``bash "$TMPDIR/../…/dev/stdin"``).
- A child shell's ``cd -`` stays where it starts (zsh sets ``$OLDPWD`` to its own folder, bash and sh leave it
  unset): only the same shell's code (``eval``, a function, ``$(…)``) goes back to the caller's ``$OLDPWD``.

Each case runs through the gate and, when zsh and bash are installed, through real zsh (the run's shell, with
the options Claude Code sets) from the vault root, with ``$OLDPWD`` a KB folder as a previous ``cd`` may leave
it: a deny is a command that really prints the stand-in note's line, an allow one that doesn't. Synthetic vault
only.
"""

from __future__ import annotations

import shutil
import subprocess
import time
from pathlib import Path

import pytest

from scout.hooks import kb_read_gate as gate
from scout.kb import live_run
from tests.integration.test_kb_read_gate_zsh import OPTIONS
from tests.unit.test_hooks_kb_read_gate import RUN, _denied, _payload

MARK = "kb-only-line"  # appears only in the KB note
UP = "../" * 40  # more `..` steps than any temp folder is deep: they climb to `/`
NOTE = "cat k*/p*/n.md"  # the read, from the vault root


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A home with a vault at ``~/Vault`` (a git repository) holding a stand-in note at
    ``knowledge-base/projects/n.md``."""
    h = tmp_path / "home"
    v = h / "Vault"
    files = {
        "knowledge-base/projects/n.md": f"{MARK}\n",
        "knowledge-base/top.md": f"{MARK}\n",
        "docs/a.md": "docs-line\n",
        "docs/README.md": "docs-readme\n",
        "scripts/x.sh": "echo script-ran\n",
        "scout-config.yaml": "user: {}\n",
    }
    for rel, text in files.items():
        (v / rel).parent.mkdir(parents=True, exist_ok=True)
        (v / rel).write_text(text)
    (h / "bin").mkdir()
    (h / "bin" / "x.sh").write_text("echo home-script-ran\n")
    if shutil.which("git") is not None:
        subprocess.run(["git", "init", "-q", str(v)], check=False, capture_output=True)
    monkeypatch.setenv("SCOUT_DATA_DIR", str(v))
    return h.resolve()


def _gate(home: Path, command: str):
    return gate.run(stdin=_payload("Bash", {"command": command}, home / "Vault"), env={**RUN, "HOME": str(home)})


def _shell(home: Path, command: str) -> str | None:
    """What ``command`` prints under zsh from the vault root, with ``$OLDPWD`` the KB's ``projects`` folder (as a
    previous ``cd`` there may leave it); None when zsh or bash isn't installed."""
    if shutil.which("zsh") is None or shutil.which("bash") is None:
        return None
    script = f'{OPTIONS}; cd "$1/knowledge-base/projects" && cd "$1" && eval "$2"'
    res = subprocess.run(  # the run's shell: zsh with the options Claude Code evals each Bash call under
        ["zsh", "-f", "-c", script, "zsh", str(home / "Vault"), command],
        env={"HOME": str(home), "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin"},
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=10,
    )
    return res.stdout + res.stderr


# ----- A: a folder built from an expansion and a literal KB part -------------------------------------------

BUILT = 'x=$(pwd); cd "$x/knowledge-base"'
BUILT_DIR = 'x=$(pwd); cd "$x/knowledge-base/projects"'

# ----- B: a folder the gate can't place -------------------------------------------------------------------

# ----- C: the directory stack, and `cd -` with an $OLDPWD the gate doesn't know ----------------------------

STACKED = "pushd knowledge-base/projects >/dev/null; pushd / >/dev/null"

DENY = [
    # A
    f"{BUILT} && cat projects/n.md",
    f"{BUILT} && printf 'cat projects/n.md\\n' | sh",
    f"{BUILT} && printf 'cat projects/n.md\\n' | eval sh",
    f"{BUILT} && printf 'cat projects/n.md\\n' | (true; sh)",
    f"{BUILT} && sh <<< 'cat projects/n.md'",
    f"f() {{ cat projects/n.md; }}; {BUILT} && f",
    f"{BUILT_DIR} && printf 'cat n.md\\n' | sh",
    f'{BUILT_DIR} && x=$(cat n.md); echo "$x"',
    f"{BUILT_DIR} && eval 'cat n*.md'",
    # B
    'cd "$(git rev-parse --show-toplevel)/knowledge-base/projects" && cat n.md',
    'cd "$(pwd)/knowledge-base/projects" && cat n.md',
    "cd \"$(pwd)/knowledge-base/projects\" && printf 'cat n.md\\n' | sh",
    'cd "$(echo knowledge-base/projects)" && cat n.md',
    'x=$(echo Vault/knowledge-base/projects); cd ~/"$x" && cat n.md',
    'x=$(echo Vault/knowledge-base); cd ~/"$x" && cat p*/n.md',
    'cd "$(pwd)/knowledge-base" && grep -r kb-only .',
    # C
    'x=$(cd ~-; cat n.md); echo "$x"',
    "cd ~-; cat n.md",
    "cd ~- && cat n.md",
    "cd -; cat n.md",
    "cat ~-/n.md",
    f'{STACKED}; x=$(pushd +1 >/dev/null; cat n.md); echo "$x"',
    f"{STACKED}; eval 'pushd +1 >/dev/null; cat n.md'",
    f"{STACKED}; pushd +1 >/dev/null; cat n.md",
    f"cd /dev; cd -; bash ~-/stdin <<< '{NOTE}'",
    f"cd /dev/fd; cd -; bash ~-/0 <<< '{NOTE}'",
    f"pushd /dev >/dev/null; popd >/dev/null; bash ~-/stdin <<< '{NOTE}'",
    # D: a shell's script named relative to the folder under /dev
    'cd /dev && printf "cat $OLDPWD/k*/p*/n.md" | bash stdin',
    'cd /dev && bash ./stdin <<< "cat $OLDPWD/k*/p*/n.md"',
    'cd /dev/fd && printf "cat $OLDPWD/k*/p*/n.md" | bash 0',
    'cd /dev && source stdin <<< "cat $OLDPWD/k*/p*/n.md"',
    # E: relative and home-based script words that climb to /
    f"printf '{NOTE}\\n' | bash {UP}dev/stdin",
    f"printf '{NOTE}\\n' | bash {UP}dev/fd/0",
    f"printf '{NOTE}\\n' | bash {UP}dev/std?n",
    f"printf '{NOTE}\\n' | bash {UP}*/stdin",
    f"printf '{NOTE}\\n' | bash ./{UP}dev/stdin",
    f"printf '{NOTE}\\n' | sh {UP}dev/stdin",
    f"d={UP.rstrip('/')}; printf '{NOTE}\\n' | bash \"$d/dev/stdin\"",
    f"printf '{NOTE}\\n' | source {UP}dev/stdin",
    f"printf '{NOTE}\\n' | . {UP}dev/stdin",
    f"printf '{NOTE}\\n' | bash ~/{UP}dev/stdin",
    f"printf '{NOTE}\\n' | bash \"$HOME/{UP}dev/stdin\"",
    f"printf '{NOTE}\\n' | bash \"$TMPDIR/{UP}dev/stdin\"",
    f"bash {UP}dev/stdin <<< '{NOTE}'",
    # a child shell's text the caller expanded first: the caller's $OLDPWD, not the child's own
    'cd docs && sh -c "cat $OLDPWD/k*/p*/n.md"',
    'cd knowledge-base/projects; cd ../../docs; bash -c "cd $OLDPWD; cat n.md"',
    "cd docs && sh <<EOF\ncat $OLDPWD/k*/p*/n.md\nEOF",
]


@pytest.mark.parametrize("command", DENY)
def test_a_read_from_a_folder_the_gate_cant_place_or_a_script_that_climbs_to_stdin_is_denied(
    home: Path, command: str
) -> None:
    out = _shell(home, command)
    assert out is None or MARK in out, out  # the shell really reads the note
    assert _denied(_gate(home, command)), command


ALLOW = [
    "cd docs && cat a.md",
    'cd "$(git rev-parse --show-toplevel)" && ls',
    'cd "$(git rev-parse --show-toplevel)" && cat docs/a.md',
    'cd "$(git rev-parse --show-toplevel)/docs" && cat README.md',
    'cd "$(pwd)" && cat docs/a.md',
    'x=$(pwd); cd "$x/docs" && cat a.md',
    "x=$(pwd); cd \"$x/docs\" && printf 'cat a.md\\n' | sh",
    "cd docs && cd - && ls",
    "cd docs; cd -; cat docs/a.md",
    "cd -; ls",
    "pushd docs >/dev/null && cat a.md && popd >/dev/null",
    "pushd docs >/dev/null; popd >/dev/null; cat docs/a.md",
    "cd ~-; ls",
    "bash ../Vault/scripts/x.sh",
    "bash scripts/x.sh",
    "bash ./scripts/x.sh",
    "bash ~/bin/x.sh",
    'bash "$HOME/bin/x.sh"',
    "cd docs && bash ../scripts/x.sh",
    "cd scripts && bash x.sh",
    # a child shell's `cd -` stays where it starts: it never goes back to the caller's $OLDPWD
    "cd knowledge-base/projects; cd ../../docs; sh -c 'cd -; cat n.md'",
    "cd knowledge-base/projects; cd ../../docs; bash -c 'cd - >/dev/null; cat n.md'",
    "cd knowledge-base/projects; cd ../../docs; zsh -fc 'cd - >/dev/null; cat n.md'",
    "cd knowledge-base/projects; cd ../../docs; printf 'cd -; cat n.md\\n' | sh",
]


@pytest.mark.parametrize("command", ALLOW)
def test_harmless_folders_and_scripts_are_allowed(home: Path, command: str) -> None:
    out = _shell(home, command)
    assert out is None or MARK not in out, out  # the shell reads no note
    assert _gate(home, command) is None, command


@pytest.mark.parametrize(
    ("word", "cwd", "oldpwd", "names_stdin"),
    [
        ("/dev/stdin", "", None, True),
        ("stdin", "/dev/", None, True),
        ("./stdin", "/dev/", None, True),
        ("0", "/dev/fd/", None, True),
        ("stdin", "", None, False),  # the session's folder: a file named so
        ("stdin", "docs/", None, False),
        ("stdin", live_run.UNPLACED_CWD, None, True),  # a folder the gate can't place may be /dev
        ("x.sh", live_run.UNPLACED_CWD, None, False),
        ("../../../dev/stdin", "", None, True),  # climbs from the session's folder: to / and below
        ("../../dev/stdin", "", None, False),  # /Users/dev/stdin: two steps up from the vault isn't /
        ("../scripts/x.sh", "", None, False),
        ("~/../../../../../../../../../../dev/stdin", "", None, True),
        ("$HOME/../../../../../../../../../../dev/stdin", "", None, True),
        ("$TMPDIR/../../../../../../../dev/stdin", "", None, True),
        ("$TMPDIR/x.sh", "", None, False),
        ("~-/stdin", "", "/dev/", True),
        ("~-/stdin", "", None, True),  # an $OLDPWD the gate doesn't know
        ("~-/x.sh", "", "/dev/", False),
        ("-", "", None, True),
    ],
)
def test_stdin_named_places_the_word_first(
    monkeypatch: pytest.MonkeyPatch, word: str, cwd: str, oldpwd: str | None, names_stdin: bool
) -> None:
    monkeypatch.setitem(live_run._STATE, "session_cwd", "/Users/u/Vault")
    monkeypatch.setitem(live_run._STATE, "home", "/Users/u")
    monkeypatch.setitem(live_run._STATE, "vars", {})
    monkeypatch.setitem(live_run._STATE, "seg_cwd", cwd)
    monkeypatch.setitem(live_run._STATE, "seg_oldpwd", oldpwd)
    assert live_run._stdin_named(word) is names_stdin


@pytest.mark.parametrize(
    ("word", "folded"),
    [
        ("/Users/u/Vault/../../../dev/stdin", "/dev/stdin"),
        ("/Users/u/Vault/../../dev/stdin", "/Users/dev/stdin"),  # two steps up, never two cancelling each other
        ("/a/../..", "/"),
        ("/..", "/"),
        ("/../../dev/stdin", "/dev/stdin"),
        ("/dev/fd//3", "/dev/fd/3"),
        ("/dev/./fd/3", "/dev/fd/3"),
        ("x/..", "x/.."),  # a relative word keeps its steps: where it starts is the caller's to say
        ("", ""),
    ],
)
def test_fd_normal_takes_each_step_as_the_kernel_does(word: str, folded: str) -> None:
    assert live_run._fd_normal(word) == folded


def test_reads_from_an_unplaced_folder_stay_quick_in_a_large_kb(home: Path) -> None:
    """The KB is listed once per call, and only when a read's folder can't be placed: 3,000 notes and 200 reads
    from an unplaced folder stay well under the watchdog."""
    kb = home / "Vault" / "knowledge-base" / "people"
    kb.mkdir(parents=True)
    for i in range(3000):
        (kb / f"p{i}.md").write_text("x\n")
    reads = " ".join(f"new{i}.md" for i in range(200))
    started = time.monotonic()
    assert _gate(home, f'cd "$(pwd)/docs" && cat {reads}') is None
    assert _gate(home, 'cd "$(pwd)/docs" && cat p17.md') is None  # no KB path ends with docs/p17.md
    assert _denied(_gate(home, 'cd "$(pwd)/people" && cat p17.md'))
    assert time.monotonic() - started < 3.0
