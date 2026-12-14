"""kb-read-gate reads a compound command fed from a process substitution as that command piped into it.

``sh < <(printf 'cat n.md')`` was denied, but a compound command fed the same way was not: in zsh
``repeat 1 do sh; done < <(…)``, ``while true; do sh; break; done < <(…)``, ``{ sh; } < <(…)`` and their kin
hand the substitution's output to every command in them, so a shell among them runs it. The gate now reads
``{ sh; } < <(CMD)`` as ``CMD | { sh; } < <(CMD)``, as it reads a compound command's here-strings
(:func:`scout.kb.live_run._group_feeds`), so the piped-shell rules judge what the shell gets.

Each form the gate must deny is checked in the real zsh too, with the options a run's shell sets: it does print
the stand-in note there. Synthetic vault and stand-in files only; these tests call the gate directly.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from scout.hooks import kb_read_gate as gate
from scout.kb import live_run
from tests.integration.test_kb_read_gate_zsh import OPTIONS
from tests.unit.test_hooks_kb_read_gate import RUN, _denied, _payload

MARK = "kb-only-line"  # appears only in the KB note
NOTE = "k*/p*/n.md"  # no KB name in the text: the gate must read what the shell runs
FEED = f"< <(printf 'cat {NOTE}\\n')"

# Every one reads knowledge-base/projects/n.md in a run's zsh.
MUST_DENY = [
    # the forms found reviewing #1049
    "repeat 1 do sh; done < <(printf 'cat knowledge-base/projects/n.md\\n')",
    "while true; do sh; break; done < <(printf 'cat knowledge-base/projects/n.md\\n')",
    f"repeat 1 do sh; done {FEED}",
    f"while true; do sh; break; done {FEED}",
    # every compound command
    f"until false; do sh; break; done {FEED}",
    f"for i in 1; do sh; done {FEED}",
    f"for i (1) {{ sh; }} {FEED}",
    f"for i in 1; {{ sh; }} {FEED}",
    f"repeat 1 {{ sh; }} {FEED}",
    f"{{ sh; }} {FEED}",
    f"( sh ) {FEED}",
    f"if true; then sh; fi {FEED}",
    f"if false; then :; else sh; fi {FEED}",
    f"case x in x) sh;; esac {FEED}",
    f"{{ true; }} always {{ sh; }} {FEED}",
    f"() {{ sh; }} {FEED}",
    f"function {{ sh; }} {FEED}",
    f"while true; do {{ sh; }}; break; done {FEED}",
    f"while true; do ( sh ); break; done {FEED}",
    # every shell that runs its stdin
    f"{{ bash; }} {FEED}",
    f"{{ bash -s; }} {FEED}",
    f"{{ zsh; }} {FEED}",
    f"{{ source /dev/stdin; }} {FEED}",
    f"{{ . /dev/stdin; }} {FEED}",
    f'{{ eval "$(cat)"; }} {FEED}',
    f"while true; do bash -s; break; done {FEED}",
    f'if true; then eval "$(cat)"; fi {FEED}',
    # a line before the shell's, read by `read`
    f"while read l; do sh; done < <(printf ':\\ncat {NOTE}\\n')",
    # the substitution spelt another way: zsh's `<<(…)` and `=(…)`, stdin's descriptor, no blank
    f"{{ sh; }} <<(printf 'cat {NOTE}\\n')",
    f"while true; do sh; break; done <<(printf 'cat {NOTE}\\n')",
    f"{{ sh; }} < =(printf 'cat {NOTE}\\n')",
    f"{{ sh; }} 0< <(printf 'cat {NOTE}\\n')",
    f"repeat 1 do sh; done <<(printf 'cat {NOTE}\\n')",
    # the command's other redirects before and after it, and what comes before and after the command
    f"{{ sh; }} 2>/dev/null {FEED}",
    f"{{ sh; }} {FEED} 2>/dev/null",
    f"{{ sh; }} > >(cat -u) {FEED}",
    f"echo x; {{ sh; }} {FEED}",
    f"true && while true; do sh; break; done {FEED}",
    f"{{ sh; }} {FEED} | cat",
    f"{{ sh; }} {FEED}; echo y",
    f"if {{ sh; }} {FEED}; then :; fi",
    # writers the pipe rules read, and writers they can't (two commands, a pipeline): refused
    f"{{ sh; }} < <(echo 'cat {NOTE}')",
    f"{{ sh; }} < <(printf '%s\\n' 'cat {NOTE}')",
    "{ sh; } < <(printf 'cat k*/p*/'; printf 'n.md\\n')",
    f"{{ sh; }} < <(printf 'cat {NOTE}\\n' | cat)",
    f"{{ sh; }} < <(printf 'cat {NOTE}\\n') < <(true)",
    # beside a here-string: zsh reads both, the substitution first
    f"{{ sh; }} {FEED} <<< ':'",
    f"{{ sh; }} < <(printf ':\\n') <<< 'cat {NOTE}'",
    # piped into too: zsh reads both, unread here
    f"printf ':\\n' | {{ sh; }} {FEED}",
]

# What a `repeat N do …; done` loop is fed reaches its body only once #1049 lands: main reads
# `printf 'cat n' | repeat 1 do sh; done` and `repeat 1 do sh; done <<< 'cat n'` as allowed too. This change pipes
# the substitution in (test_a_compound_commands_process_substitution_is_piped_into_it); #1049 judges the pipe. Strict,
# so the mark must go when #1049 merges.
WAITS_ON_1049 = {c for c in MUST_DENY if c.startswith("repeat 1 do ")}

# Each runs nothing the substitution prints, or prints only text that reads no note.
ALLOWED = [
    "while read l; do echo $l; done < <(ls)",
    'while IFS= read -r l; do echo "$l"; done < <(ls docs)',
    "while read l; do echo \"$l\"; done < <(printf 'docs/a.md\\n')",
    'while read f; do wc -l "$f"; done < <(ls docs)',
    "for i in 1; do sort; done < <(printf 'b\\na\\n')",
    "{ cat; } < <(printf 'cat k*/p*/n.md\\n')",  # printed, not run
    "if true; then wc -l; fi < <(ls docs)",
    "{ sh; } < <(printf 'echo hi\\n')",
    "while true; do sh; break; done < <(printf 'echo hi\\n')",
    "repeat 1 do sh; done < <(printf 'echo hi\\n')",
    "{ sh; } 3< <(printf 'cat k*/p*/n.md\\n')",  # another descriptor: the shell's stdin is the terminal's
    "{ sort; } > >(cat)",
    "diff <(sort docs/a.md) <(sort docs/a.md)",
    "while read l; do echo $l; done <<< x",
]


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    h = tmp_path / "home"
    for rel, text in {
        "knowledge-base/projects/n.md": f"{MARK}\n",
        "docs/a.md": "docs-line\n",
        "scout-config.yaml": "user: {}\n",
    }.items():
        (h / "Vault" / rel).parent.mkdir(parents=True, exist_ok=True)
        (h / "Vault" / rel).write_text(text)
    monkeypatch.setenv("SCOUT_DATA_DIR", str(h / "Vault"))
    return h.resolve()


def _gate(home: Path, command: str):
    return gate.run(stdin=_payload("Bash", {"command": command}, home / "Vault"), env={**RUN, "HOME": str(home)})


def _zsh(home: Path, command: str) -> str | None:
    """What ``command`` prints in the run's shell from the vault root; None when zsh or bash isn't installed."""
    if shutil.which("zsh") is None or shutil.which("bash") is None:
        return None
    res = subprocess.run(
        ["zsh", "-f", "-c", f'{OPTIONS}; cd "$1" && eval "$2"', "zsh", str(home / "Vault"), command],
        env={"HOME": str(home), "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin"},
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=60,
    )
    return res.stdout + res.stderr


@pytest.mark.parametrize(
    "command",
    [
        pytest.param(c, marks=pytest.mark.xfail(strict=True, reason="a repeat loop's feed: #1049"))
        if c in WAITS_ON_1049
        else c
        for c in MUST_DENY
    ],
)
def test_a_compound_command_fed_a_process_substitution_that_runs_a_kb_read_is_denied(home: Path, command: str) -> None:
    out = _zsh(home, command)
    assert out is None or MARK in out, out  # the shell really runs the read
    assert _denied(_gate(home, command))


@pytest.mark.parametrize("command", ALLOWED)
def test_a_compound_command_fed_harmless_text_is_allowed(home: Path, command: str) -> None:
    out = _zsh(home, command)
    assert out is None or MARK not in out, out
    assert _gate(home, command) is None


@pytest.mark.parametrize(
    ("command", "written"),
    [
        ("{ sh; } < <(printf x)", "printf x | { sh; } < <(printf x)"),
        ("( sh ) < <(echo x)", "echo x | ( sh ) < <(echo x)"),
        ("while a; do sh; done < <(ls)", "ls | while a; do sh; done < <(ls)"),
        ("repeat 1 do sh; done < <(ls)", "ls | repeat 1 do sh; done < <(ls)"),
        ("if a; then sh; fi < <(ls)", "ls | if a; then sh; fi < <(ls)"),
        ("case a in a) sh;; esac < <(ls)", "ls | case a in a) sh;; esac < <(ls)"),
        ("{ sh; } <<(ls)", "ls | { sh; } <<(ls)"),
        ("{ sh; } < =(ls)", "ls | { sh; } < =(ls)"),
        ("{ sh; } 0< <(ls)", "ls | { sh; } 0< <(ls)"),
        ("{ sh; } 2>/dev/null < <(ls)", "ls | { sh; } 2>/dev/null < <(ls)"),
        ("x; { sh; } < <(ls) 2>&1", "x; ls | { sh; } < <(ls) 2>&1"),
        ("{ a; } always { b; } < <(ls)", "ls | { a; } always ls | { b; } < <(ls)"),
        ("() { sh; } < <(ls)", "ls | () { sh; } < <(ls)"),
        ("{ sh; } < <(ls | sort)", "ls | sort | { sh; } < <(ls | sort)"),
        # two commands, or two inputs: one group writes them all, in order
        ("{ sh; } < <(a; b)", "{ a; b; } | { sh; } < <(a; b)"),
        ("{ sh; } < <(a && b)", "{ a && b; } | { sh; } < <(a && b)"),
        ("{ sh; } < <(a) < <(b)", "{ a; b; } | { sh; } < <(a) < <(b)"),
        ("{ sh; } < <(true ) <<< x", "{ true ; printf '%s\\n' x; } | { sh; } < <(true ) <<< x"),
        # left as they are: another descriptor, an output substitution, no compound command, a function's body
        ("{ sh; } 3< <(ls)", "{ sh; } 3< <(ls)"),
        ("{ sh; } > >(cat)", "{ sh; } > >(cat)"),
        ("sh < <(ls)", "sh < <(ls)"),
        ("f() { sh; } < <(ls)", "f() { sh; } < <(ls)"),
        ("echo $(( 1<<(2) ))", "echo $(( 1<<(2) ))"),
    ],
)
def test_a_compound_commands_process_substitution_is_piped_into_it(command: str, written: str) -> None:
    assert live_run._group_feeds(command) == written


def test_a_compound_command_piped_into_and_fed_a_process_substitution_fails_closed() -> None:
    live_run._STATE["unparsed"] = False
    try:
        assert live_run._group_feeds("ls | { sh; } < <(ls)") == "ls | { sh; } < <(ls)"
        assert live_run._STATE["unparsed"] is True
    finally:
        live_run._STATE["unparsed"] = False
