"""kb-read-gate reads zsh's brace groups written without blanks as the groups they are.

A run's shell is zsh, where IGNORE_BRACES and IGNORE_CLOSE_BRACES are unset: a ``{`` that starts a command word
opens a group however the word goes on, and a ``}`` that closes no brace of its own word closes one when a blank,
a line break, ``;``, ``&``, ``|``, ``<``, ``>``, ``)`` or the end follows it. So ``{cat x}`` runs ``cat x`` and
``{bash} <<< 'cat x'`` runs bash on the text. The gate's word splitter took ``{cat`` as one word and never saw the
command; :func:`scout.kb.live_run.zsh_glued_groups` now writes the groups apart for every reader.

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
from scout.kb.live_run import run_escape, zsh_glued_groups
from tests.unit.test_hooks_kb_read_gate import RUN, _denied, _payload

# The options a run's shell sets before it evaluates a command (Claude Code's shell snapshot).
_RUN_SETOPTS = "setopt NO_EXTENDED_GLOB NO_BARE_GLOB_QUAL NO_BRACE_CCL NO_MAGIC_EQUAL_SUBST NO_RC_QUOTES NO_EQUALS"
_STAND_IN = "stand-in note text\n"

# Every one reads knowledge-base/projects/n.md in a run's zsh.
MUST_DENY = [
    # the shapes found first
    "{cat k*/p*/n.md}",
    "{head k*/p*/n.md}",
    "echo x; {cat k*/p*/n.md}",
    "if true; then {cat k*/p*/n.md}; fi",
    "x=1 && {cat k*/p*/n.md} | head -1",
    "{bash} <<< 'cat k*/p*/n.md'",
    "{sh} <<< 'cat k*/p*/n.md'",
    "{bash -s} <<< 'cat k*/p*/n.md'",
    "{source /dev/stdin} <<< 'cat k*/p*/n.md'",
    "{eval \"$(printf 'cat k*/p*/n.md')\"}",
    "f(){bash -s}; f <<< 'cat k*/p*/n.md'",
    "f(){bash \"$1\"}; f /dev/stdin <<< 'cat k*/p*/n.md'",
    "{cat k*/p*/n.md;}",
    # a `}` with a blank before it, or a `{` with one after it, closes or opens the same group
    "{cat k*/p*/n.md }",
    "{ cat k*/p*/n.md}",
    "{ bash }<<<'cat k*/p*/n.md'",
    # nested groups, and a group in a subshell, a substitution or backquotes
    "{ {cat k*/p*/n.md} }",
    "{{cat k*/p*/n.md} }",
    "{(cat k*/p*/n.md)}",
    "({cat k*/p*/n.md})",
    "echo $({cat k*/p*/n.md})",
    'x=`{cat k*/p*/n.md}`; echo "$x"',
    # what may follow the `}`, and what may come before the `{`
    "{cat k*/p*/n.md} && echo ok",
    "{cat k*/p*/n.md}; echo y",
    "{cat k*/p*/n.md}|cat",
    "{cat k*/p*/n.md}>/dev/stdout",
    "{cat k*/p*/n.md}\n",
    "{cat k*/p*/n.md\n}",
    "{cat k*/p*/n.md}  # a comment",
    "{true}&&{cat k*/p*/n.md}",
    "{true}|{cat k*/p*/n.md}",
    "{true};{cat k*/p*/n.md}",
    "! {cat k*/p*/n.md}",
    "time {cat k*/p*/n.md}",
    "repeat 1 {cat k*/p*/n.md}",
    "() {cat k*/p*/n.md}",
    "f() {cat k*/p*/n.md}; f",
    "{true} always {cat k*/p*/n.md}",
    "if {true}; then {cat k*/p*/n.md}; fi",
    "while {false}; do :; done; {cat k*/p*/n.md}",
    "for i in 1; do {cat k*/p*/n.md}; done",
    "for i in 1; {cat k*/p*/n.md}",
    "for i (1) {cat k*/p*/n.md}",
    "case x in x) {cat k*/p*/n.md};; esac",
    # the command word and its reads spelled other ways
    "{cat <k*/p*/n.md}",
    "{<k*/p*/n.md cat}",
    "{cat}<knowledge-base/projects/n.md",
    "{cat} < k*/p*/n.md",
    "{\\cat k*/p*/n.md}",
    "{'cat' k*/p*/n.md}",
    "{c''at k*/p*/n.md}",
    "{FOO=1 cat k*/p*/n.md}",
    "{exec cat k*/p*/n.md}",
    "{command cat k*/p*/n.md}",
    "{cat ${PWD}/k*/p*/n.md}",
    "{cat knowledge-base/projects/{n,n}.md}",
    # a group's here-string or here-document is every command's in it, glued or not
    "{ bash; } <<< 'cat k*/p*/n.md'",
    "( sh ) <<< 'cat k*/p*/n.md'",
    "{ sh; } 2>/dev/null <<< 'cat k*/p*/n.md'",
    "{ true; bash; } <<EOF\ncat k*/p*/n.md\nEOF",
    "{bash}<<EOF\ncat k*/p*/n.md\nEOF",
    "if {sh} <<< 'cat k*/p*/n.md'; then :; fi",
    # ... and a call's is its function body's, as is the code sh -c, eval and a wrapper run
    "f(){bash -s}; f <<EOF\ncat k*/p*/n.md\nEOF",
    "f() { sh; }; f <<< 'cat k*/p*/n.md'",
    "f(){sh}; f 2>/dev/null <<< 'cat k*/p*/n.md'",
    "sh -c 'sh' <<< 'cat k*/p*/n.md'",
    "eval sh <<< 'cat k*/p*/n.md'",
    "nice sh <<< 'cat k*/p*/n.md'",
    # in code zsh runs again
    "eval '{cat k*/p*/n.md}'",
    "zsh -c '{cat k*/p*/n.md}'",
    "printf '{cat k*/p*/n.md}' | zsh",
]

# Braces that are no group: brace lists, `${…}`, quoted programs, find's `{}`. And a group that reads no note.
ALLOWED = [
    "echo {a,b}",
    "echo a{b,c}d",
    "printf '%s\\n' {1..3}",
    "ls docs/{a,b}*",
    "wc -c docs/a.{md,txt}",
    "echo ${HOME} ${#HOME}",
    "echo ${x:-a b}",
    "jq '{a: .b}' docs/a.md",
    "awk '{print $1}' docs/a.md",
    "find docs -name '*.md' -exec wc -l {} \\;",
    "echo '{cat k*/p*/n.md}'",
    "{cat docs/a.md}",
    "{ cat docs/a.md; }",
    "f(){echo hi}; f",
    "{true} && {wc -c docs/a.md}",
    "{ cat; } <<< hello",
    '{read a; echo "$a"} <<< docs/a.md',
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
def test_a_glued_brace_group_that_reads_a_note_is_denied(home: Path, command: str) -> None:
    _denied(_run(home, command))


@pytest.mark.parametrize("command", ALLOWED)
def test_brace_lists_expansions_and_plain_groups_are_allowed(home: Path, command: str) -> None:
    assert _run(home, command) is None


_ZSH = shutil.which("zsh", path="/bin:/usr/bin")


def _zsh_prints_stand_in(tmp_path: Path, command: str) -> bool:
    """Whether the run's zsh, given ``command`` as a run's Bash call is (eval'd after the run's setopts), prints
    the stand-in note it reads, in a folder holding only stand-in files."""
    note = tmp_path / "knowledge-base" / "projects" / "n.md"
    note.parent.mkdir(parents=True, exist_ok=True)
    note.write_text(_STAND_IN)
    assert _ZSH is not None
    done = subprocess.run(
        [
            _ZSH,
            "-f",
            "-c",
            f'{_RUN_SETOPTS}; [[ -o ignorebraces || -o ignoreclosebraces ]] && exit 9; eval "$1"',
            "zsh",
            command,
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        timeout=20,
        env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path)},
    )
    assert done.returncode != 9, "the shell's brace options aren't a run's"
    return _STAND_IN.strip() in done.stdout


@pytest.mark.skipif(_ZSH is None, reason="no zsh")
@pytest.mark.parametrize("command", MUST_DENY)
def test_each_denied_form_really_reads_the_note_in_zsh(tmp_path: Path, command: str) -> None:
    assert _zsh_prints_stand_in(tmp_path, command)


@pytest.mark.skipif(_ZSH is None, reason="no zsh")
@pytest.mark.parametrize(
    "command",
    [
        "{{cat k*/p*/n.md}}",  # the first `}` is glued to the second: plain text, and the outer group never closes
        "{cat k*/p*/n.md}x",  # `}x` is plain text: the group never closes
        "{cat k*/p*/n.md}}",  # `n.md}` is the word read
        "echo {cat k*/p*/n.md}",  # not where a command starts: `{cat` is a word, and the `}` closes nothing
        "x{cat k*/p*/n.md}",
        "{cat,k*/p*/n.md}",  # a group running a command named `cat,…`
        "{cat k*/p*/n.md'}'",
    ],
)
def test_braces_zsh_reads_as_no_group_of_cat_run_nothing(tmp_path: Path, command: str) -> None:
    assert not _zsh_prints_stand_in(tmp_path, command)


@pytest.mark.parametrize(
    ("command", "written"),
    [
        ("{cat x}", "{ cat x ; }"),
        ("{cat x;}", "{ cat x;}"),
        ("{ cat x }", "{ cat x ; }"),
        ("{ cat x; }", "{ cat x; }"),
        ("{{cat x} }", "{ { cat x ; } ; }"),
        ("{{cat x}}", "{ { cat x} ; }"),
        ("f(){bash -s}; f", "f(){ bash -s ; }; f"),
        ("{bash} <<< 'cat x'", "{ bash ; } <<< 'cat x'"),
        ("a && {b}|{c}", "a && { b ; }|{ c ; }"),
        ("echo $({cat x})", "echo $({ cat x ; })"),
        ("x=`{cat x}`", "x=`{ cat x ; }`"),
        ("repeat 2 {cat x}", "repeat 2 { cat x ; }"),
        ("{cat x&}", "{ cat x&}"),
        ("{cat x\n}", "{ cat x\n}"),
        ("{cat x}y", "{ cat x}y"),
        ("{x}>f", "{ x ; }>f"),
        # left as they are
        ("echo {a,b}", "echo {a,b}"),
        ("{echo,hi}", "{echo,hi}"),
        ("{1..3}", "{1..3}"),
        ("cp x.{md,bak} y", "cp x.{md,bak} y"),
        ("echo ${x:-a b} ${y}", "echo ${x:-a b} ${y}"),
        ("jq '{a: .b}' f", "jq '{a: .b}' f"),
        ('echo "{cat x}"', 'echo "{cat x}"'),
        ("find . -exec wc {} \\;", "find . -exec wc {} \\;"),
        ("echo \\{cat x\\}", "echo \\{cat x\\}"),
        ("echo a}b", "echo a}b"),
        ("x=$(date) {y,z}", "x=$(date) {y,z}"),
        ("cat <<< {a}", "cat <<< {a}"),
        # a here-document's body is text; the commands after it are read
        ("python3 - <<'EOF'\n{\"a\": 1}\nEOF\n{cat x}", "python3 - <<'EOF'\n{\"a\": 1}\nEOF\n{ cat x ; }"),
        ("cat <<EOF\n{cat x}\nEOF", "cat <<EOF\n{cat x}\nEOF"),
    ],
)
def test_glued_groups_are_written_apart(command: str, written: str) -> None:
    assert zsh_glued_groups(command) == written


@pytest.mark.parametrize(
    ("command", "written"),
    [
        ("{ bash; } <<< 'cat x'", "printf '%s\\n' 'cat x' | { bash; } <<< 'cat x'"),
        ("( sh ) 2>/dev/null <<< x; y", "printf '%s\\n' x | ( sh ) 2>/dev/null <<< x; y"),
        ("{ sh; } <<__scout_hd_0__", "cat <<__scout_hd_0__ | { sh; } <<__scout_hd_0__"),
        ("{ sh; } <<< a <<< b", "{ printf '%s\\n' a; printf '%s\\n' b; } | { sh; } <<< a <<< b"),
        ("if { sh; } <<< x; then :; fi", "if printf '%s\\n' x | { sh; } <<< x; then :; fi"),
        # left as they are: no group, or a function's body (fed at each call)
        ("bash <<< x", "bash <<< x"),
        ("echo $(sh) <<< x", "echo $(sh) <<< x"),
        ("echo ${x} <<< x", "echo ${x} <<< x"),
        ("f() { sh; } <<< x", "f() { sh; } <<< x"),
        ("{ sh; } > out", "{ sh; } > out"),
    ],
)
def test_a_groups_input_text_is_piped_into_it(command: str, written: str) -> None:
    assert live_run._group_feeds(command) == written


@pytest.mark.parametrize(
    ("command", "form"),
    [
        ("{git commit --no-verify -m x}", "--no-verify"),
        ("{true}&&{git commit --no-verify -m x}", "--no-verify"),
        ("f(){git commit --no-verify -m x}; f", "--no-verify"),
        ("{export SCOUT_MODE=x}", "env"),
        ("{nohup sleep 9}", "detach"),
    ],
)
def test_the_run_escape_reads_glued_groups_too(command: str, form: str) -> None:
    assert run_escape(command) == form
    assert live_run.zsh_glued_groups(command) != command
