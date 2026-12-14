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
import time
from collections.abc import Callable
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
    # ... piped into as well: both inputs reach it (zsh's MULTIOS), and an echo piped in stays read
    "echo 'cat k*/p*/n.md' | { sh; } <<< ':'",
    "echo 'cat k*/p*/n.md' | ( sh ) <<< ':'",
    "printf 'cat k*/p*/n.md\\n' | { bash; } <<< true",
    "echo 'cat k*/p*/n.md' | { sh; } <<EOF\n:\nEOF",
    "echo 'cat k*/p*/n.md' | { sh; } 2>/dev/null <<< ':'",
    "true; echo 'cat k*/p*/n.md' | { sh; } <<< ':'",
    "echo ':' | { sh; } <<< 'cat k*/p*/n.md'",
    "echo ':' | {sh} <<< 'cat k*/p*/n.md'",
    "echo ':' |& { sh; } <<< 'cat k*/p*/n.md'",
    # ... wherever zsh runs the group: after repeat's count, a case pattern, always, an anonymous function's `()`
    "repeat 1 { sh; } <<< 'cat k*/p*/n.md'",
    "repeat 1 {sh} <<< 'cat k*/p*/n.md'",
    "case x in x) { sh; } <<< 'cat k*/p*/n.md';; esac",
    "case x in x) {sh} <<< 'cat k*/p*/n.md';; esac",
    "case x in x) ( sh ) <<< 'cat k*/p*/n.md';; esac",
    "case x in (x) {sh} <<< 'cat k*/p*/n.md';; esac",
    "{ sh; } always { :; } <<< 'cat k*/p*/n.md'",
    "{ :; } always { sh; } <<< 'cat k*/p*/n.md'",
    "{ sh; } > >(cat) <<< 'cat k*/p*/n.md'",
    "() { sh; } <<< 'cat k*/p*/n.md'",
    "for i (1) { sh; } <<< 'cat k*/p*/n.md'",
    "for i in 1; { sh; } <<< 'cat k*/p*/n.md'",
    # ... and a compound command's: if, the loops, case
    "if true; then sh; fi <<< 'cat k*/p*/n.md'",
    "if true; then {sh}; fi <<< 'cat k*/p*/n.md'",
    "if true; then sh; fi <<EOF\ncat k*/p*/n.md\nEOF",
    "for i in 1; do sh; done <<< 'cat k*/p*/n.md'",
    "while true; do sh; break; done <<< 'cat k*/p*/n.md'",
    "while sh; do break; done <<< 'cat k*/p*/n.md'",
    "until false; do sh; break; done <<< 'cat k*/p*/n.md'",
    "case x in x) sh;; esac <<< 'cat k*/p*/n.md'",
    "echo ':' | if true; then sh; fi <<< 'cat k*/p*/n.md'",
    "echo 'cat k*/p*/n.md' | if true; then sh; fi <<< ':'",
    "{ sh; } <<< 'echo a' <<< 'cat k*/p*/n.md'",
    # a case pattern spelled as a closing word closes nothing
    "if true; then case x in (fi) :;; x) sh;; esac; fi <<< 'cat k*/p*/n.md'",
    "while true; do x=$(case y in (done) :;; esac); sh; break; done <<< 'cat k*/p*/n.md'",
    # a producer's own redirects, or a stream the pipe rules can't read beside the group's input
    "echo ':' 2>&1 | { sh; } <<< 'cat k*/p*/n.md'",
    "echo ':' &>/dev/null | { sh; } <<< 'cat k*/p*/n.md'",
    "echo ':' >&- | { sh; } <<< 'cat k*/p*/n.md'",
    "echo ':' 1>&2 | if true; then sh; fi <<< 'cat k*/p*/n.md'",
    "echo ':' <<< x | { sh; } <<< 'cat k*/p*/n.md'",
    "cat /dev/null | { sh; } <<< 'cat k*/p*/n.md'",
    # the pipe's text runs on into the input with no line break between (zsh's MULTIOS)
    "printf 'cat k*/p*/n' | { sh; } <<< '.md'",
    "echo -n 'cat k*/p*/n' | if true; then sh; fi <<< '.md'",
    "echo 'cat k*/p*/n\\c' | { sh; } <<< '.md'",
    # a process substitution with a blank in it, as a redirect's target
    "{ sh; } > >(cat -u) <<< 'cat k*/p*/n.md'",
    "{ sh; } < <(true ) <<< 'cat k*/p*/n.md'",
    "if true; then sh; fi > >(cat -u) <<< 'cat k*/p*/n.md'",
    # anonymous functions, with `function` and with arguments
    "function () { sh; } <<< 'cat k*/p*/n.md'",
    "function { sh; } <<< 'cat k*/p*/n.md'",
    "() { sh; } a b <<< 'cat k*/p*/n.md'",
    "function -T { sh; } <<< 'cat k*/p*/n.md'",
    # an `in` that ends no `case … in` header leaves the closing word after it a closing word
    "while true; do sh; break; (while :; do break; : in; done); done <<< 'cat k*/p*/n.md'",
    "if true; then sh; (if :; then : in; fi); fi <<< 'cat k*/p*/n.md'",
    "if true; then sh; if :; then echo in; fi|cat; fi <<< 'cat k*/p*/n.md'",
    "for x in 1; do sh; (for y in 2; do : in; done); done <<< 'cat k*/p*/n.md'",
    # `<<-` drops the body's leading tabs before it is joined to the pipe's text
    "printf 'cat k*/p*/n' | { sh; } <<-EOF\n\t.md\nEOF",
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
    # several inputs, and a pipe beside them, are one text the piped-shell rules read
    "{ sh; } <<< 'echo a' <<< 'echo b'",
    "echo 'echo a' | { sh; } <<< 'echo b'",
    "if true; then sh; fi <<< 'echo a'",
    "for f in a b; do echo $f; done <<< x",
    "while read l; do echo $l; done <<< 'a b'",
    "case x in x) cat;; esac <<< hi",
    "{ sh; }" + " <<< ':'" * 32,
    "echo 'echo a' 2>&1 | { sh; } <<< 'echo b'",
    "printf 'echo ' | { sh; } <<< 'a'",
    "case x in (fi) cat;; esac <<< hi",
    "for i in 1; do echo $i; done|sort",
    "if true; then case x in (fi) :;; x) echo;; esac; fi <<< hi",
    "() { echo $1; } a <<< hi",
    "{ { echo a; } } <<< hi",
    "ls docs | while read f; do wc -l \"docs/$f\"; done <<< ''",
    "while read l; do case $l in a|done) break;; esac; done <<< hi",
    "function -T f { echo a; } <<< hi",
    "printf 'echo ' | { sh; } <<-EOF\n\ta\nEOF",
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
        ("{{cat x} }", "{ { cat x ; } }"),  # no `;` between closers: `} }` stays one command's end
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
        ("{ sh; } <<< a <<< b", "printf '%s\\n' a b | { sh; } <<< a <<< b"),
        ("if { sh; } <<< x; then :; fi", "if printf '%s\\n' x | { sh; } <<< x; then :; fi"),
        ("{ sh; } > >(cat) <<< x", "printf '%s\\n' x | { sh; } > >(cat) <<< x"),
        ("repeat 2 { sh; } <<< x", "printf '%s\\n' x | repeat 2 { sh; } <<< x"),
        ("case a in a) { sh; } <<< x;; esac", "case a in a) printf '%s\\n' x | { sh; } <<< x;; esac"),
        ("{ a; } always { b; } <<< x", "printf '%s\\n' x | { a; } always printf '%s\\n' x | { b; } <<< x"),
        ("() { sh; } <<< x", "printf '%s\\n' x | () { sh; } <<< x"),
        # a compound command's own input
        ("if a; then sh; fi <<< x", "printf '%s\\n' x | if a; then sh; fi <<< x"),
        ("for i in 1; do sh; done <<< x", "printf '%s\\n' x | for i in 1; do sh; done <<< x"),
        ("while a; do for i (1) { b; }; done <<< x", "printf '%s\\n' x | while a; do for i (1) { b; }; done <<< x"),
        ("case a in a) sh;; esac <<< x", "printf '%s\\n' x | case a in a) sh;; esac <<< x"),
        ("x; if a; then sh; fi <<__scout_hd_0__", "x; cat <<__scout_hd_0__ | if a; then sh; fi <<__scout_hd_0__"),
        # piped into: an echo's or printf's text joins the inputs in its place
        ("echo a | { sh; } <<< b", "printf '%s' 'a\n'b'\n' | { sh; } <<< b"),
        ("then printf a |& ( sh ) <<< b", "then printf '%s' ab'\n' |& ( sh ) <<< b"),  # glued, as zsh reads it
        ("echo ':' 2>&1 | { sh; } <<< x", "printf '%s' ':\n'x'\n' | { sh; } <<< x"),
        ("{ sh; } > >(cat -u) <<< x", "printf '%s\\n' x | { sh; } > >(cat -u) <<< x"),
        ("{ sh; } < <(true ) <<< x", "printf '%s\\n' x | { sh; } < <(true ) <<< x"),
        ("function () { sh; } <<< x", "printf '%s\\n' x | function () { sh; } <<< x"),
        ("function { sh; } <<< x", "printf '%s\\n' x | function { sh; } <<< x"),
        ("function -T { sh; } <<< x", "printf '%s\\n' x | function -T { sh; } <<< x"),
        ("function -T f { sh; } <<< x", "function -T f { sh; } <<< x"),  # a named function's body
        ("ls d | { sh; } <<< ''", "ls d | { sh; } <<< ''"),  # an empty line after the pipe: the pipe rules
        ("() { sh; } a b <<< x", "printf '%s\\n' x | () { sh; } a b <<< x"),
        (
            "if a; then case x in (fi) :;; x) sh;; esac; fi <<< y",
            "printf '%s\\n' y | if a; then case x in (fi) :;; x) sh;; esac; fi <<< y",
        ),
        # left as they are: no group, a function's body (fed at each call), or a pipe the piped-shell rules judge
        ("bash <<< x", "bash <<< x"),
        ("echo $(sh) <<< x", "echo $(sh) <<< x"),
        ("echo ${x} <<< x", "echo ${x} <<< x"),
        ("f() { sh; } <<< x", "f() { sh; } <<< x"),
        ("f() ( sh ) <<< x", "f() ( sh ) <<< x"),
        ("function f { sh; } <<< x", "function f { sh; } <<< x"),
        ("{ sh; } > out", "{ sh; } > out"),
        ("a{ sh; } <<< x", "a{ sh; } <<< x"),
        ("x always { sh; } <<< y", "x always printf '%s\\n' y | { sh; } <<< y"),
        ("cat f | { sh; } <<< x", "cat f | { sh; } <<< x"),
        ("echo done <<< x", "echo done <<< x"),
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


@pytest.mark.parametrize(
    ("command", "opens"),
    [
        ("if a; then b; fi", {16: 0}),
        ("x; while a; do b; done", {22: 3}),
        ("case a in a) b;; esac", {21: 0}),
        ("for i (1) { a; }; until b; do c; done", {37: 18}),  # a short form has no `done`
        ("echo if; echo fi", {}),  # arguments, not keywords
        ("do a; done; fi; esac", {10: -1, 14: -1, 20: -1}),  # nothing open to close
        ("if a; then case x in (fi) :;; esac; fi", {34: 11, 38: 0}),  # a case pattern closes nothing
        ("x=$(case y in (done) :;; esac)", {29: 4}),
        ("case a in b) c;; esac|cat", {21: 0}),
        ("while a; do : in; done", {22: 0}),  # `in` ends no case header: `done` closes the loop
        ("if a; then echo in; fi|cat", {22: 0}),
        ("while a; do case $l in a|done) b;; esac; done", {39: 12, 45: 0}),  # an alternative is a pattern
        ("case x in\n fi) a;; esac", {23: 0}),
        ("repeat 3 do a; done", {19: 0}),
    ],
)
def test_compound_commands_are_paired_by_their_closing_words(command: str, opens: dict[int, int]) -> None:
    assert live_run._compound_openers(command) == opens


def test_a_here_document_mark_without_a_body_still_feeds_the_mark(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(live_run._STATE, "bodies", [])
    command = "{ sh; } <<__scout_hd_3__"
    assert live_run._group_feeds(command) == "cat <<__scout_hd_3__ | " + command


def test_a_tab_stripped_here_document_body_drops_its_leading_tabs() -> None:
    assert live_run._split_heredocs("x <<-EOF\n\t\t.md\n\ta\tb\n\tEOF\n")[1] == [(".md\na\tb", True)]
    assert live_run._split_heredocs("x <<EOF\n\t.md\nEOF\n")[1] == [("\t.md", True)]


@pytest.mark.parametrize(
    "command",
    [
        "cat f | { sh; } <<< x",  # a stream the pipe rules can't read, beside the group's own
        "echo ':' <<< x | { sh; } <<< y",
        "printf 'a\\c' | { sh; } <<< b",  # printf's `\c` isn't modelled
        "fi <<< x",  # a closing word that closes nothing
    ],
)
def test_input_the_feed_cannot_read_fails_closed(command: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(live_run._STATE, "unparsed", False)
    monkeypatch.setitem(live_run._STATE, "bodies", [])
    assert live_run._group_feeds(command) == command
    assert live_run._STATE["unparsed"]


def test_too_many_open_compound_commands_fail_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(live_run._STATE, "unparsed", False)
    assert live_run._compound_openers("if a; then " * (live_run.MAX_GROUP_INPUTS * 8 + 1)) == {}
    assert live_run._STATE["unparsed"]


def _best_of_3(call: Callable[[], object]) -> float:
    times = []
    for _ in range(3):
        started = time.perf_counter()
        call()
        times.append(time.perf_counter() - started)
    return min(times)


def test_a_compound_command_fed_past_the_limit_is_denied_unchecked_and_fast(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Past the limit the feed reads none of the inputs: it hands the command back as it was and fails closed.

    Fast is judged against a control on the same runner, not in seconds (a loaded CI runner took 5.7 s): a plain
    ``cat`` given the same 3000 here-strings, which the gate walks in full. Measured 0.8 of the control (0.40 s to
    0.50 s here), so a walk that went quadratic in the inputs fails.
    """
    feeds: list[tuple[bool, bool]] = []  # each feed: (handed back as it was, failed closed)
    real = live_run._group_feeds

    def counted(command: str) -> str:
        fed = real(command)
        feeds.append((fed == command, live_run._STATE["unparsed"]))
        return fed

    monkeypatch.setattr(live_run, "_group_feeds", counted)
    wide = "{ sh; }" + " <<< ':'" * 3000
    for shape in ("{ cat; }" + " <<< a" * (live_run.MAX_GROUP_INPUTS + 1), wide):
        feeds.clear()
        _denied(_run(home, shape))
        assert feeds == [(True, True)]
    control = "cat" + " <<< ':'" * 3000
    assert _run(home, control) is None
    assert _best_of_3(lambda: _run(home, wide)) < 2 * _best_of_3(lambda: _run(home, control))
