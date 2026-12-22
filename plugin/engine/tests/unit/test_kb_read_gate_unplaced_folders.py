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

import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from scout.hooks import kb_read_gate as gate
from scout.kb import live_run
from tests.integration.test_kb_read_gate_zsh import OPTIONS
from tests.unit.test_hooks_kb_read_gate import RUN, _denied, _payload
from tests.unit.test_kb_read_gate_scoutctl_files import DREAMING_HELPER

MARK = "kb-only-line"  # appears only in the KB note
UP = "../" * 40  # more `..` steps than any temp folder is deep: they climb to `/`
NOTE = "cat k*/p*/n.md"  # the read, from the vault root
OLD_NOTE = "cat $OLDPWD/k*/p*/n.md"  # the read from the vault root, by a shell in another folder
AWAY = "cd knowledge-base/projects; cd ../../docs"  # $OLDPWD is the note's folder
STACKED_TMP = "pushd knowledge-base/projects >/dev/null; pushd /tmp >/dev/null"  # ~1 is the note's folder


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


# Programs a case runs that a machine may not have.
_OPTIONAL = ("timeout", "stdbuf", "caffeinate", "dash", "ksh")


def _shell(home: Path, command: str) -> str | None:
    """What ``command`` prints under zsh from the vault root, with ``$OLDPWD`` the KB's ``projects`` folder (as a
    previous ``cd`` there may leave it); None when zsh or bash isn't installed."""
    if shutil.which("zsh") is None or shutil.which("bash") is None:
        return None
    if any(re.search(rf"(?<![\w/-]){p}(?![\w-])", command) and shutil.which(p) is None for p in _OPTIONAL):
        return None  # macOS has no `timeout` or `stdbuf`, Linux no `caffeinate`: the gate is still asked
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
    # ... or on its stdin, or in a variable it inherits (review of #1046, B1)
    *(
        f"{AWAY}; {tail}"
        for tail in (
            'printf "cat $OLDPWD/n.md" | sh -c sh',
            'printf "cat $OLDPWD/n.md" | bash -c sh',
            'printf "cat $OLDPWD/n.md" | env sh -c sh',
            "printf \"cat $OLDPWD/n.md\" | zsh -fc 'zsh -f'",
            "export o=$OLDPWD; sh -c 'cat $o/n.md'",
            "typeset -x o=$OLDPWD; sh -c 'cat $o/n.md'",
            "o=$OLDPWD; export o; sh -c 'cat $o/n.md'",
            "export o=$OLDPWD; printf 'cat $o/n.md' | sh",
        )
    ),
    # a `cd` the walk doesn't follow: in a group, branch or loop, eval's text, a function, behind a precommand (B2)
    "{ cd -; cat n.md; }",
    'if true; then cd "$(pwd)/knowledge-base"; fi; cat top.md',
    "! cd ~-; cat n.md",
    "builtin cd -; cat n.md",
    "eval 'cd ~-'; cat n.md",
    'f(){ cd "$(pwd)/knowledge-base"; }; f; cat top.md',
    "while true; do cd -; break; done; cat n.md",
    *(f"{pre} cd -; cat n.md" for pre in ("time", "noglob", "nocorrect", "-", "repeat 1")),
    # ... and the same to /dev, and code a here-string feeds that runs a shell on stdin (B3)
    *(f'cd /dev && {pre} bash stdin <<< "{OLD_NOTE}"' for pre in ("env", "timeout 5", "stdbuf -o0", "/usr/bin/env")),
    f"cd /dev && eval 'bash ./stdin' <<< \"{OLD_NOTE}\"",
    f'cd /dev && f(){{ bash stdin; }}; f <<< "{OLD_NOTE}"',
    f"cd /dev && bash -c 'bash stdin' <<< \"{OLD_NOTE}\"",
    f'{{ cd /dev; }}; bash stdin <<< "{OLD_NOTE}"',
    f'builtin cd /dev; bash stdin <<< "{OLD_NOTE}"',
    f'eval cd /dev; bash stdin <<< "{OLD_NOTE}"',
    f'cdpath=(/); cd dev; bash stdin <<< "{OLD_NOTE}"',
    f"bash -c 'bash /dev/stdin' <<< '{NOTE}'",
    # a pushd stack entry in a read word, and CDPATH set as a statement
    *(f"{STACKED_TMP}; cat {entry}/n.md" for entry in ("~1", "~+1", "~-1", "$dirstack[1]", "${dirstack[1]}")),
    "CDPATH=knowledge-base; cd projects; cat n.md",
    "cdpath=(knowledge-base); cd projects; cat n.md",
    "export CDPATH=knowledge-base; cd projects; cat n.md",
]


def _needs(shell: str, command: str) -> object:
    return pytest.param(command, marks=pytest.mark.skipif(shutil.which(shell) is None, reason=f"no {shell}"))


MULTI = f"printf '{NOTE}\\n' |"  # zsh feeds a child the pipe and its here-strings both (MULTIOS)
DENY_ROUND3 = [
    # dash and ksh keep the $OLDPWD zsh exports: their `cd -` goes back to the caller's folder
    *(_needs(sh, f"{AWAY}; {sh} -c 'cd - >/dev/null; cat n.md'") for sh in ("dash", "ksh")),
    _needs("dash", f"{AWAY}; printf 'cd - >/dev/null; cat n.md\\n' | dash"),
    _needs("dash", f"{AWAY}; dash <<< 'cd - >/dev/null; cat n.md'"),
    _needs("dash", f"{AWAY}; env dash -c 'cd - >/dev/null; cat n.md'"),
    # a pipe and a here-string or here-document, or two here-strings, all fed to the code a segment runs
    f"{MULTI} bash -c 'bash /dev/stdin' <<< 'true'",
    f"{MULTI} eval 'bash /dev/stdin' <<< 'true'",
    f"f(){{ bash /dev/stdin; }}; {MULTI} f <<< 'true'",
    f"{MULTI} sh -c 'sh' <<< 'true'",
    f"{MULTI} bash -c 'bash /dev/stdin' <<'E'\ntrue\nE",
    f"bash <<< '{NOTE}' <<< 'true'",
    f"bash <<'E' <<< 'true'\n{NOTE}\nE",
    # a `cd` or eval spelt with quotes or backslashes
    *(
        f"{form}; cat n.md"
        for form in (
            "ev''al 'cd -'",
            "e\\val 'cd -'",
            "eval \"c\"'d -'",
            "eval c'd -'",
            "eval 'c''d -'",
            "eval c\\d -",
            'eval "c\\d -"',
            "{ c\\d -; }",
            "if true; then c\\d -; fi",
            "f(){ c\\d -; }; f",
            "builtin c\\d -",
        )
    ),  # fmt: skip
    # code the shell sources or keeps as a function
    "functions[f]='cd ~-'; f; cat n.md",
    "functions+=([f]='cd ~-'); f; cat n.md",
    "typeset functions[f]='cd ~-'; f; cat n.md",
    "declare functions[f]='cd ~-'; f; cat n.md",
    ". /dev/stdin <<< 'cd ~-'; cat n.md",
    "source <(echo 'cd ~-'); cat n.md",
    "echo 'cd ~-' | source /dev/stdin; cat n.md",
    # the caller's $OLDPWD carried to a child in forms the gate doesn't follow
    *(
        f"{AWAY}; {form}"
        for form in (
            "export o=$OLDPWD[1,-1]; sh -c 'cat $o/n.md'",
            "n=OLDPWD; export o=${(P)n}; sh -c 'cat $o/n.md'",
            "export o=$(cd - >/dev/null; pwd); sh -c 'cat $o/n.md'",
            "o=~-; export o; sh -c 'cat $o/n.md'",
            "typeset -x o=~-; sh -c 'cat $o/n.md'",
            "env o=$OLDPWD sh -c 'cat $o/n.md'",
            "o=$OLDPWD env sh -c 'cat $o/n.md'",
            "OP=$OLDPWD sh -c 'cat \"$OP\"/n.md'",
            "sh -c 'cat \"$1\"/n.md' _ ~-",
        )
    ),
    f"{STACKED_TMP}; export o=$dirstack[1]; sh -c 'cat $o/n.md'",
    "cd docs && export o=~-; sh -c 'cat $o/k*/p*/n.md'",
    "hash -d k=knowledge-base/projects; cat ~k/n.md",
]


@pytest.mark.parametrize("command", DENY_ROUND3)
def test_round_3s_leaks_are_denied(home: Path, command: str) -> None:
    out = _shell(home, command)
    assert out is None or MARK in out, out  # the shell really reads the note
    assert _denied(_gate(home, command)), command


@pytest.mark.parametrize(
    "command",
    [
        f"{AWAY}; sh -c 'cd -; cat n.md'",
        f"{AWAY}; bash -c 'cd - >/dev/null; cat n.md'",
        f"{AWAY}; zsh -fc 'cd - >/dev/null; cat n.md'",
        f"{AWAY}; printf 'cd -; cat n.md\\n' | sh",
    ],
)
def test_a_childs_cd_back_may_be_the_callers_folder(home: Path, command: str) -> None:
    """A child's `cd -` may go back to the caller's folder (dash, ksh, a newer bash keep the $OLDPWD zsh exports),
    so it is denied for every shell, even those that start with their own (review of #1046, round 3)."""
    assert _denied(_gate(home, command)), command


# Forms that read the note only on macOS: APFS ignores case, the boot volume links to /, caffeinate.
BOOT = "/Volumes/Macintosh HD"
# Only where the boot volume's folder links to / (macOS): elsewhere these paths lead nowhere near /dev.
_BOOT_LINK = pytest.mark.skipif(os.path.realpath(BOOT) != "/", reason="no boot volume link")
DENY_MACOS = [
    *(
        pytest.param(command, marks=_BOOT_LINK)
        for command in (
            f"printf '{NOTE}' | bash \"/System/Volumes/Data{BOOT}/dev/stdin\"",
            f"printf '{NOTE}' | bash \"{BOOT}{BOOT}/dev/stdin\"",
            f'cd "{BOOT}{BOOT}/dev" && bash stdin <<< "{OLD_NOTE}"',
            f"printf '{NOTE}' | bash \"/Volumes/./Macintosh HD/dev/stdin\"",
            f"printf '{NOTE}' | bash \"/Volumes/../Volumes/Macintosh HD/dev/stdin\"",
        )
    ),
    f"printf '{NOTE}' | bash /DEV/stdin",
    f"bash /Dev/fd/0 <<< '{NOTE}'",
    f'cd /DEV && bash stdin <<< "{OLD_NOTE}"',
    f'cd /dev && caffeinate -i bash stdin <<< "{OLD_NOTE}"',
    pytest.param(f"printf '{NOTE}' | bash \"{BOOT}/dev/stdin\"", marks=_BOOT_LINK),
]


@pytest.mark.parametrize("command", DENY_MACOS)
def test_a_device_spelt_as_macos_reads_it_is_denied(home: Path, command: str) -> None:
    if sys.platform == "darwin":
        out = _shell(home, command)
        assert out is None or MARK in out, out
    assert _denied(_gate(home, command)), command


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
    # the dreaming helper: a program on a here-document behind `timeout` (test_kb_read_gate_scoutctl_files)
    DREAMING_HELPER,
    # a fixed folder's variable after an OLDPWD carrier is still that folder: n.md is no file there
    'top=$(cd docs && git rev-parse --show-toplevel); cat "$HOME/n.md"',
    "cd docs; echo $OLDPWD; cat $TMPDIR/n.md",
    'cd ~1; cat "$TMPDIR/n.md"',
    # a `cd` in text a program is given, or a child shell runs, doesn't move this shell: n.md is no file here
    "echo 'cd -; x'; cat n.md",
    'git log --grep "cd - fix" -1 >/dev/null; cat n.md',
    "sh -c 'cd -'; cat n.md",
    "(cd docs && ls); cat n.md",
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
        ("/DEV/stdin", "/dev/stdin"),  # APFS ignores case
        ("/Dev/fd/0", "/dev/fd/0"),
        ("/Users/U/Notes.md", "/Users/U/Notes.md"),  # only a device path is folded
        ("/Volumes/no-such-volume/dev/stdin", "/Volumes/no-such-volume/dev/stdin"),  # not a link to /
        ("", ""),
    ],
)
def test_fd_normal_takes_each_step_as_the_kernel_does(word: str, folded: str) -> None:
    assert live_run._fd_normal(word) == folded


def test_a_tail_glob_with_many_double_stars_stays_quick() -> None:
    """Each `**` is a repeated group in the regex, and each more multiplies its backtracking on a path that doesn't
    match, so the check is how many the regex holds (a run of them is one; past four apart, one), not seconds."""
    tails = ("**/" * 24 + "zzz/n.md", "**/x*/" * 12 + "zzz/n.md", "**/**/**/a/*.md", "**/x*/" * 4 + "n.md")
    for tail in tails:
        assert gate._tail_glob(tail).count(")*") <= 4, tail  # `(?:[^/]*/)*` per `**`
    assert gate._tail_glob("**/**/**/a/*.md") == gate._tail_glob("**/a/*.md")
    assert gate._tail_glob("**/x*/" * 12 + "n.md") == gate._tail_glob("**/n.md")  # a superset: any path ending so
    started = time.monotonic()
    for tail in tails:
        re.search(f"(?:^|/){gate._tail_glob(tail)}$", "knowledge-base/" + "xa/" * 30 + "n.md")
    # A backstop for a hang only: the backtracking is in the C regex engine, which the group count stands in for.
    assert time.monotonic() - started < 30


def test_reads_from_an_unplaced_folder_stay_quick_in_a_large_kb(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The KB is listed once per call, and only when a read's folder can't be placed, and a read is matched only
    against the KB paths with its last name: 3,000 notes and 200 reads from an unplaced folder stay well under the
    watchdog. The check is that work, not seconds (0.2 s here was tight on a shared CI runner): listing the KB per
    read, or matching each read against every KB path, is 200 listings or 600,000 paths matched."""
    kb = home / "Vault" / "knowledge-base" / "people"
    kb.mkdir(parents=True)
    for i in range(3000):
        (kb / f"p{i}.md").write_text("x\n")
    reads = " ".join(f"new{i}.md" for i in range(200))
    work = {"listings": 0, "matched": 0}

    class _Counted(list):
        def __iter__(self):
            work["matched"] += len(self)
            return super().__iter__()

    list_kb = gate._list_kb

    def counted_list_kb(vault: Path, kb_paths: dict[str, list[tuple[str, str]]]) -> None:
        work["listings"] += 1
        list_kb(vault, kb_paths)
        for name, listed in kb_paths.items():
            kb_paths[name] = _Counted(listed)

    monkeypatch.setattr(gate, "_list_kb", counted_list_kb)
    assert _gate(home, f'cd "$(pwd)/docs" && cat {reads}') is None
    assert _gate(home, 'cd "$(pwd)/docs" && cat p17.md') is None  # no KB path ends with docs/p17.md
    assert _denied(_gate(home, 'cd "$(pwd)/people" && cat p17.md'))
    assert work["listings"] <= 3, work  # once per call at most
    assert work["matched"] <= 10, work  # the paths named p17.md, once a call
