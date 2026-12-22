"""kb-read-gate reads the body of zsh's ``repeat N`` loop as it reads a ``while`` or ``for`` body.

zsh's ``repeat N do …; done``, ``repeat N { …; }`` and ``repeat N cmd`` run their body N times on the loop's own
stdin, so ``printf 'cat <note>' | repeat 1 do sh; done`` runs the note's ``cat`` just as ``| while true; do sh;
break; done`` does. The pipe rules took the member's first command as ``repeat`` with its count and never saw the
``sh`` in the body: :func:`scout.kb.live_run._zsh_repeats` now puts a separator after the count, so the body's
first command is a segment of its own and reads the member's stdin.

Each form the gate must deny is checked in the real /bin/zsh too, with the options a run's shell sets: it does
print a stand-in note there. Synthetic vault and stand-in files only; these tests call the gate directly.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from scout.hooks import kb_read_gate as gate
from scout.kb import live_run
from tests.unit.test_hooks_kb_read_gate import RUN, _denied, _payload

# The options a run's shell sets before it evaluates a command (Claude Code's shell snapshot).
_RUN_SETOPTS = "setopt NO_EXTENDED_GLOB NO_BARE_GLOB_QUAL NO_BRACE_CCL NO_MAGIC_EQUAL_SUBST NO_RC_QUOTES NO_EQUALS"
_STAND_IN = "stand-in note text\n"
_P = "printf 'cat k*/p*/n.md\\n'"

# Every one reads knowledge-base/projects/n.md in a run's zsh.
MUST_DENY = [
    # the shape found first, and its spellings
    f"{_P} | repeat 1 do sh; done",
    f"{_P} | repeat 1 do bash; done",
    f"{_P} | repeat 2 do sh; done",
    f"{_P} | repeat 1 do sh -s; done",
    f"{_P} | repeat 1 do true; sh; done",
    f"{_P} | repeat 1 do eval sh; done",
    f'{_P} | repeat 1 do read l; eval "$l"; done',
    f"{_P} | repeat $((1)) do sh; done",
    f"{_P} | repeat 1\ndo sh\ndone",
    f"{_P} | repeat 1 do sh\ndone",
    f"{_P} | repeat 1 do (sh); done",
    f"{_P} | repeat 1 do {{ sh; }}; done",
    f"{_P} |& repeat 1 do sh; done",
    f"{_P} | repeat 1 do sh; done 2>/dev/null",
    f"{_P} | repeat 1 do sh; done | cat",
    f"{_P} | repeat 1 do sh; done; true",
    f"{_P} | repeat 1 do sh; done && true",
    "echo 'cat k*/p*/n.md' | repeat 1 do sh; done",
    # the short forms: a brace group, and one command
    f"{_P} | repeat 1 {{ sh; }}",
    f"{_P} | repeat 1 {{ true; sh; }}",
    f"{_P} | repeat 1 sh",
    f"{_P} | repeat 1 bash -s",
    f"{_P} | repeat 1 exec sh",
    f"{_P} | repeat 1 env sh",
    f"{_P} | repeat 1 time sh",
    # a short form's command takes its own here-string
    "repeat 1 sh <<< 'cat k*/p*/n.md'",
    "repeat 1 bash -s <<< 'cat k*/p*/n.md'",
    "x=1; repeat 1 sh <<< 'cat k*/p*/n.md'",
    # ... and the long form's input is its body's (zsh_glued_groups' _group_feeds pipes it in), glued groups too
    "repeat 1 do sh; done <<< 'cat k*/p*/n.md'",
    "repeat 1 do bash -s; done <<< 'cat k*/p*/n.md'",
    "repeat 1 do sh; done <<EOF\ncat k*/p*/n.md\nEOF",
    "echo ':' | repeat 1 do sh; done <<< 'cat k*/p*/n.md'",
    "repeat 1 {sh} <<< 'cat k*/p*/n.md'",
    f"{_P} | repeat 1 {{sh}}",
    # nested, and inside the other compound commands
    f"{_P} | repeat 1 do repeat 1 do sh; done; done",
    f"{_P} | repeat 1 repeat 1 sh",
    f"{_P} | while true; do repeat 1 do sh; done; break; done",
    f"{_P} | if true; then repeat 1 sh; fi",
    f"{_P} | {{ repeat 1 sh; }}",
    f"{_P} | (repeat 1 sh)",
    f"{_P} | (true; repeat 1 do sh; done)",
    # in the folder the shell is in, and code run with the pipe's stdin
    "printf 'cat n.md\\n' | (cd k*/p* && repeat 1 do sh; done)",
    "cd knowledge-base/projects && printf 'cat n.md\\n' | repeat 1 do sh; done",
    f"{_P} > >(repeat 1 do sh; done)",
    f"f() {{ repeat 1 do sh; done; }}; {_P} | f",
    f"{_P} | eval 'repeat 1 do sh; done'",
    # after a command that ends with no separator: `))`, `]]`, `)` or `}` before then/do/else/elif/always (review)
    f"{_P} | if (( 1 )) then repeat 1 sh; fi",
    f"{_P} | if [[ 1 ]] then repeat 1 sh; fi",
    f"{_P} | if (true) then repeat 1 sh; fi",
    f"{_P} | if {{ true; }} then repeat 1 sh; fi",
    f"{_P} | if false; then :; elif (true) then repeat 1 sh; fi",
    f"{_P} | while (( i++ < 1 )) do repeat 1 sh; done",
    f"{_P} | while [[ $((i++)) -lt 1 ]] do repeat 1 sh; done",
    f"{_P} | while {{ (( i++ < 1 )) }} do repeat 1 sh; done",
    f"{_P} | ( {{ :; }} always {{ repeat 1 sh; }} )",
    "{ :; } always { repeat 1 sh <<< 'cat k*/p*/n.md'; }",
    # ... and a `{` or a body right after one: anonymous functions, short loops and ifs
    f"{_P} | () {{ repeat 1 sh; }}",
    "() { repeat 1 sh; } <<< 'cat k*/p*/n.md'",
    "() repeat 1 sh <<< 'cat k*/p*/n.md'",
    f"{_P} | () repeat 1 sh",
    f"{_P} | while (( i++ < 1 )) {{ repeat 1 sh; }}",
    f"{_P} | while (( i++ < 1 )) {{ repeat 1 do sh; done; }}",
    f"{_P} | while (( i++ < 1 )) repeat 1 sh",
    f"{_P} | until (( i++ >= 1 )) {{ repeat 1 sh; }}",
    f"{_P} | while [[ $((i++)) -lt 1 ]] {{ repeat 1 sh; }}",
    f"{_P} | if (( 0 )) {{ :; }} else {{ repeat 1 sh; }}",
    # ... and a case pattern's bare `)` inside a subshell or a substitution
    f"{_P} | (case x in x) repeat 1 sh;; esac)",
    f"{_P} | (case x in x|y) repeat 1 sh;; esac)",
    f"{_P} | {{ if true; then (case x in x) repeat 1 sh;; esac); fi; }}",
    f"{_P} | repeat 1 do (case x in x) repeat 1 sh;; esac); done",
    "echo $(case x in x) repeat 1 sh <<< 'cat k*/p*/n.md';; esac)",
    # ... and a function defined with glued empty parens, its body a `repeat` (review round 3)
    f"{_P} | {{ f() repeat 1 sh; f; }}",
    f"{_P} | (f() repeat 1 sh; f)",
    f"{_P} | (function f() repeat 1 sh; f)",
    f"{_P} | {{ f() repeat 1 do sh; done; f; }}",
    f"{_P} | {{ f.x() repeat 1 sh; f.x; }}",
    f"{_P} | {{ f() repeat 1 sh\nf; }}",
    f"{_P} | {{ f() repeat 1 sh; f }}",
    f"{_P} | if true; then f() repeat 1 sh; f; fi",
    "{ f() repeat 1 sh; f; } <<< 'cat k*/p*/n.md'",
]

# zsh runs them, and none reads a note.
ALLOWED = [
    "repeat 3 echo hi",
    "repeat 2 do echo hi; done",
    "repeat 1 { echo hi; }",
    "printf x | repeat 1 do cat; done",
    "printf x | repeat 1 { cat; }",
    "printf x | repeat 1 cat",
    "printf 'ls docs\\n' | repeat 1 do sh; done",
    "printf 'cat docs/a.md\\n' | repeat 1 do sh; done",
    "printf 'cat docs/a.md\\n' | repeat 1 sh",
    "ls docs | repeat 1 do head -1; done",
    "repeat 1 do cat docs/a.md; done",
    'ls docs | while read l; do repeat 1 echo "$l"; done',
    "echo repeat 1 do sh; echo done",
    # `repeat` as a word, not a command: a for or select list, after a word a `)`, `}` or backquote ends (review)
    "for w in repeat 1 cat knowledge-base/projects/n.md; do :; done",
    "printf 'cat k*/p*/n.md\\n' | for w in repeat 1 sh; do echo $w; done",
    "select x in repeat 1 sh; do break; done </dev/null",
    "echo ${HOME} repeat 1 cat knowledge-base/projects/n.md",
    "printf 'cat k*/p*/n.md\\n' | echo `date` repeat 1 sh",
    "printf 'cat k*/p*/n.md\\n' | echo ${HOME} repeat 1 sh",
    "echo {a,b} repeat 1 cat knowledge-base/projects/n.md",
    "printf 'cat k*/p*/n.md\\n' | echo $(true) repeat 1 sh",
]


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A home with a vault at ``~/Vault`` holding a stand-in note at ``knowledge-base/projects/n.md``."""
    h = tmp_path / "home"
    v = h / "Vault"
    for rel in ("knowledge-base/projects/n.md", "knowledge-base/top.md", "docs/a.md", "docs/b.txt"):
        (v / rel).parent.mkdir(parents=True, exist_ok=True)
        (v / rel).write_text("x\n")
    (v / "knowledge-base.md").write_text("# KB\n")
    (v / "scout-config.yaml").write_text("user: {}\n")
    monkeypatch.setenv("SCOUT_DATA_DIR", str(v))
    return h.resolve()


def _run(home: Path, command: str):
    full = {**RUN, "HOME": str(home)}
    return gate.run(stdin=_payload("Bash", {"command": command}, home / "Vault"), env=full)


@pytest.mark.parametrize("command", MUST_DENY)
def test_a_repeat_loop_that_feeds_a_shell_a_read_is_denied(home: Path, command: str) -> None:
    _denied(_run(home, command))


@pytest.mark.parametrize("command", ALLOWED)
def test_a_harmless_repeat_loop_is_allowed(home: Path, command: str) -> None:
    assert _run(home, command) is None, command


_ZSH = shutil.which("zsh", path="/bin:/usr/bin")


def _zsh_prints_stand_in(tmp_path: Path, command: str) -> bool:
    """Whether ``command``, evaluated by the real zsh with the options a run's shell sets, prints the text of the
    stand-in note it reads, in a folder holding only stand-in files."""
    for rel, text in (("knowledge-base/projects/n.md", _STAND_IN), ("docs/a.md", "docs\n")):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text)
    assert _ZSH is not None
    done = subprocess.run(
        [_ZSH, "-f", "-c", f'{_RUN_SETOPTS}; eval "$1"', "zsh", command],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        timeout=20,
        env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path)},
    )
    return _STAND_IN.strip() in done.stdout + done.stderr


@pytest.mark.skipif(_ZSH is None, reason="no zsh")
@pytest.mark.parametrize("command", MUST_DENY)
def test_each_denied_form_really_reads_the_note_in_zsh(tmp_path: Path, command: str) -> None:
    assert _zsh_prints_stand_in(tmp_path, command)


@pytest.mark.skipif(_ZSH is None, reason="no zsh")
@pytest.mark.parametrize("command", ALLOWED)
def test_each_allowed_form_runs_in_zsh_and_reads_no_note(tmp_path: Path, command: str) -> None:
    assert not _zsh_prints_stand_in(tmp_path, command)


@pytest.mark.parametrize(
    ("command", "written"),
    [
        ("repeat 1 do sh; done", "repeat 1; do sh; done"),
        ("repeat 1 { sh; }", "repeat 1; { sh; }"),
        ("repeat 3 echo hi", "repeat 3; echo hi"),
        ("x | repeat 2 do sh; done", "x | repeat 2; do sh; done"),
        ("x |& repeat 1 sh", "x |& repeat 1; sh"),
        ("repeat $((1)) do sh; done", "repeat $((1)); do sh; done"),
        ("repeat ${n} sh", "repeat ${n}; sh"),
        ("repeat `echo 1` sh", "repeat `echo 1`; sh"),
        ("repeat '1' sh", "repeat '1'; sh"),
        ("repeat 1 repeat 2 sh", "repeat 1; repeat 2; sh"),
        ("if true; then repeat 1 sh; fi", "if true; then repeat 1; sh; fi"),
        ("while true; do repeat 1 sh; done", "while true; do repeat 1; sh; done"),
        ("(repeat 1 sh)", "(repeat 1; sh)"),
        ("{ repeat 1 sh; }", "{ repeat 1; sh; }"),
        ("x && repeat 1 sh", "x && repeat 1; sh"),
        ("! repeat 1 sh", "! repeat 1; sh"),
        ("time repeat 1 sh", "time repeat 1; sh"),
        ("echo $(repeat 1 sh)", "echo $(repeat 1; sh)"),
        ("case x in x) repeat 1 sh;; esac", "case x in x) repeat 1; sh;; esac"),
        # left as they are: a separator after the count already, no body, an argument, quoted, not the word
        ("repeat 1; do sh; done", "repeat 1; do sh; done"),
        ("repeat 1\ndo sh\ndone", "repeat 1\ndo sh\ndone"),
        ("repeat 1", "repeat 1"),
        ("repeat 1 | x", "repeat 1 | x"),
        ("echo repeat 1 do sh", "echo repeat 1 do sh"),
        ("echo 'repeat 1 sh'", "echo 'repeat 1 sh'"),
        ("git log --grep repeat 1", "git log --grep repeat 1"),
        ("repeats 1 sh", "repeats 1 sh"),
        ("x=repeat 1 sh", "x=repeat 1 sh"),
        ("./repeat 1 sh", "./repeat 1 sh"),
        ("for w in repeat 1 sh; do :; done", "for w in repeat 1 sh; do :; done"),
        ("select x in repeat 1 sh", "select x in repeat 1 sh"),
        ("function repeat 1 sh", "function repeat 1 sh"),
        ("echo ${HOME} repeat 1 sh", "echo ${HOME} repeat 1 sh"),
        ("echo $(true) repeat 1 sh", "echo $(true) repeat 1 sh"),
        ("echo `date` repeat 1 sh", "echo `date` repeat 1 sh"),
        ("echo {a,b} repeat 1 sh", "echo {a,b} repeat 1 sh"),
        ("echo $((1)) repeat 1 sh", "echo $((1)) repeat 1 sh"),
        ("x(a|b) repeat 1 sh", "x(a|b) repeat 1 sh"),
        ("echo x(a|b) repeat 1 sh", "echo x(a|b) repeat 1 sh"),
        ("echo <(true) repeat 1 sh", "echo <(true) repeat 1 sh"),
        ("a=(x y) repeat 1 sh", "a=(x y) repeat 1 sh"),
        ("echo {1..3} repeat 1 sh", "echo {1..3} repeat 1 sh"),
        # ... and where a command does start after one: a case pattern's `)`, a group's `{`, an opening backquote
        ("case x in (x) repeat 1 sh;; esac", "case x in (x) repeat 1; sh;; esac"),
        ("case x in a) :;; b|x) repeat 1 sh;; esac", "case x in a) :;; b|x) repeat 1; sh;; esac"),
        ("x; {repeat 1 sh}", "x; {repeat 1; sh}"),
        ("x=`repeat 1 sh`", "x=`repeat 1; sh`"),
        ("echo `date` `repeat 1 sh`", "echo `date` `repeat 1; sh`"),
        ("time nocorrect repeat 1 sh", "time nocorrect repeat 1; sh"),
        ("if (( 1 )) then repeat 1 sh; fi", "if (( 1 )) then repeat 1; sh; fi"),
        ("while [[ 1 ]] do repeat 1 sh; done", "while [[ 1 ]] do repeat 1; sh; done"),
        ("() { repeat 1 sh; }", "() { repeat 1; sh; }"),
        ("() repeat 1 sh", "() repeat 1; sh"),
        ("f() repeat 1 sh", "f() repeat 1; sh"),
        ("f ( ) repeat 1 sh", "f ( ) repeat 1; sh"),
        # a `repeat` inside a count is the count's, and a backslash in the count escapes what follows it
        ("repeat $(repeat 1 true) sh", "repeat $(repeat 1 true); sh"),
        ("repeat `repeat 1 true` sh", "repeat `repeat 1 true`; sh"),
        ("repeat \\3 sh", "repeat \\3; sh"),
        ("repeat 1\\ 2 sh", "repeat 1\\ 2; sh"),
        ("while (( 1 )) repeat 1 sh", "while (( 1 )) repeat 1; sh"),
        ("(case x in x) repeat 1 sh;; esac)", "(case x in x) repeat 1; sh;; esac)"),
        ("echo $(case x in x) repeat 1 sh;; esac)", "echo $(case x in x) repeat 1; sh;; esac)"),
        # where the gate can't tell, a command start (fails toward a deny): a word that may be a keyword's, a group
        ("echo time repeat 1 sh", "echo time repeat 1; sh"),
        ("echo (a|b) repeat 1 sh", "echo (a|b) repeat 1; sh"),
    ],
)
def test_a_repeat_count_is_followed_by_a_separator(command: str, written: str) -> None:
    assert live_run._zsh_repeats(command) == written
