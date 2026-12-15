"""kb-read-gate judges the command that follows a ``[[ … ]]`` test with no separator between them.

zsh ends a test at its ``]]`` and runs what follows: ``if [[ -n x ]] cat <note>``, ``while [[ … ]] { cmd }``, ``elif
[[ … ]] then cmd`` (bash takes the ``then`` and ``do`` forms too). The walk both gates use took ``[[`` for the
segment's only command and judged nothing after it, reads and writes alike.
:func:`scout.kb.live_run._zsh_tests` now puts a separator after the test, so what follows is a command of its own.
``(( … ))`` already ended where it closes, and ``[ … ]`` is a plain command zsh wants a separator after.

Each read the gate must deny is checked in the real /bin/zsh too, with the options a run's shell sets: it does print
a stand-in note there. Synthetic vault and stand-in files only; these tests call the gate directly (the prefilter
runs them in test_hook_prefilter_differential).
"""

from __future__ import annotations

import shutil
import subprocess
import time
from pathlib import Path

import pytest

from scout.hooks import kb_read_gate as gate
from scout.kb import live_run
from tests.unit.test_hooks_kb_read_gate import RUN, _denied, _payload

# The options a run's shell sets before it evaluates a command (Claude Code's shell snapshot).
_RUN_SETOPTS = "setopt NO_EXTENDED_GLOB NO_BARE_GLOB_QUAL NO_BRACE_CCL NO_MAGIC_EQUAL_SUBST NO_RC_QUOTES NO_EQUALS"
_STAND_IN = "stand-in note text\n"
_NOTE = "knowledge-base/projects/n.md"
_CAT = "cat k*/p*/n.md"

# Every one reads knowledge-base/projects/n.md in a run's zsh.
MUST_DENY = [
    # the review's forms: each command, straight after the test
    f"if [[ -n x ]] cat {_NOTE}",
    f"if [[ -n x ]] head {_NOTE}",
    "if [[ -n x ]] grep -r stand knowledge-base",
    f"if [[ -n x ]] env cat {_NOTE}",
    f"if [[ -n x ]] eval '{_CAT}'",
    f"if [[ -n x ]] sh -c '{_CAT}'",
    f"if [[ -n x ]] then {_CAT}; fi",
    # every keyword that takes a test, its group, and a test inside another command
    f"if [[ -n x ]] ( {_CAT} )",
    f"while [[ -n x ]] {{ {_CAT}; break }}",
    f"while [[ -n x ]] do {_CAT}; break; done",
    f"until [[ -z x ]] {{ {_CAT}; break }}",
    f"until [[ -z x ]] do {_CAT}; break; done",
    f"if [[ -z x ]] {{ : }} elif [[ -n x ]] {_CAT}",
    f"if [[ -z x ]] then :; elif [[ -n x ]] then {_CAT}; fi",
    f"if ! [[ -z x ]] {_CAT}",
    f"if time [[ -n x ]] {_CAT}",
    f"if repeat 1 [[ -n x ]] {_CAT}",
    f"if for i (1) [[ -n x ]] {_CAT}",
    f"if {{ [[ -n x ]] }} {_CAT}",
    f"if {{[[ -n x ]]}} {_CAT}",
    f"if ([[ -n x ]]) {_CAT}",
    f"if [[ -n x ]] && [[ -n y ]] {_CAT}",
    f"if [[ -n x ]] if [[ -n y ]] {_CAT}",
    "if [[ -n x ]] for f (k*/p*/n.md) cat $f",
    f"if [[ -n x ]] case x in x) {_CAT};; esac",
    "for f (k*/p*/n.md) if [[ -n $f ]] cat $f",
    # the test's own words: operators, patterns, classes, quotes, line breaks
    f"if [[ -n x && -n y ]] {_CAT}",
    f"if [[ -z x || -n y ]] {_CAT}",
    f"if [[ ( -n x ) ]] {_CAT}",
    f"if [[ (-n x)]] {_CAT}",
    f"if [[ x < y ]] {_CAT}",
    f"if [[ x == (x|b) ]] {_CAT}",
    f"if [[ x =~ [[:alpha:]] ]] {_CAT}",
    f"if [[ -n x\n]] {_CAT}",
    f"if [[\n-n x ]] {_CAT}",
    f"if [[ -n `echo a` ]] {_CAT}",
    f"if [[ -n $( [[ a ]] && echo b ) ]] {_CAT}",
    # a `]]` that ends no test: quoted, or inside a pattern, a substitution or a `${…}`
    f"if [[ ']]' == \"]]\" ]] {_CAT}",
    f"if [[ x == (x|]]) ]] {_CAT}",
    f"if [[ x == (a ]] b|x) ]] {_CAT}",
    f"if [[ $(echo a ]] b) != x ]] {_CAT}",
    f"if [[ -n ${{x:-a ]] b}} ]] {_CAT}",
    # the test's redirects, then the command
    f"if [[ -n x ]] >/dev/null {_CAT}",
    f"if [[ -n x ]]>/dev/null {_CAT}",
    f"if [[ -n x ]] >docs/o 2>&1 {_CAT}",
    f"if [[ -n x ]] &>docs/o {_CAT}",
    f"if [[ -n x ]] 2>&- {_CAT}",
    f'if [[ -n x ]] > "docs/a b" {_CAT}',
    f"if [[ -n x ]] > docs/a\\ b {_CAT}",
    f"if [[ -n x ]] > ${{o:-docs/o}} {_CAT}",
    f"if [[ -n x ]] > docs/$(echo a b) {_CAT}",
    f"if [[ -n x ]] > >(cat) {_CAT}",
    f"if [[ -n x ]] <<< hi then {_CAT}; fi",
    f"if [[ -n x ]] <<EOF {_CAT}\nhi\nEOF",
    # what the command is: an assignment first, quoted, built, a `cd`, a call, a shell fed through the test
    f"if [[ -n x ]] a=1 {_CAT}",
    f"if [[ -n x ]] ! {_CAT}",
    f'if [[ -n x ]] "cat" {_NOTE}',
    f"if [[ -n x ]] \\cat {_NOTE}",
    f"if [[ -n x ]] `echo cat` {_NOTE}",
    "if [[ -n x ]] cd knowledge-base; cat projects/n.md",
    f"f() {{ {_CAT}; }}; if [[ -n x ]] f",
    f"f() {{ if [[ -n x ]] {_CAT}; }}; f",
    f"echo '{_CAT}' | if [[ -n x ]] sh",
    f"echo '{_CAT}' | if [[ -n x ]] </dev/null sh",
    f"echo '{_CAT}' | if [[ -n x ]] then sh; fi",
    f"if [[ -n x ]] sh <<< '{_CAT}'",
    # ... and all of it as another shell's text
    f'echo "$(if [[ -n x ]] {_CAT})"',
    f"cat <(if [[ -n x ]] {_CAT})",
    f"zsh -c 'if [[ -n x ]] {_CAT}'",
    f"eval 'if [[ -n x ]] {_CAT}'",
    f"zsh <<< 'if [[ -n x ]] {_CAT}'",
    f"zsh <<'EOF'\nif [[ -n x ]] {_CAT}\nEOF",
    f"cat <<'EOF' | zsh\nif [[ -n x ]] {_CAT}\nEOF",
    f"cat <<EOF\n$(if [[ -n x ]] {_CAT})\nEOF",
    # arithmetic, which main already ended where it closes
    f"if (( 1 )) {_CAT}",
    f"while ((1)) {{ {_CAT}; break }}",
    f"if (( 0 )) {{ : }} elif (( 1 || 0 )) {_CAT}",
    f"if (( 1 )) eval '{_CAT}'",
]

# Where the test ends is in doubt (zsh runs none of these): refused, whatever follows.
IN_DOUBT = [
    "if [[ x == [)](a ]] b) || -n x ]] echo hi",
    "if [[ x == (a[)] ]] b) || -n x ]] echo hi",
    "[[ -n x ; echo hi",
    "if [[ -n x ]] > ${a:-${b} c} echo hi",
]

# The write gate reads the same walk: each is denied with a `;` after the test, and was allowed without one.
WRITES_DENIED = [
    "if [[ -n x ]] rm .git/hooks/pre-commit",
    "if [[ -n x ]] then rm .git/hooks/pre-commit; fi",
    "while [[ -n x ]] do rm .git/hooks/pre-commit; break; done",
    "if [[ -n x ]] env cp docs/a.md .git/hooks/pre-commit",
    "if [[ -n x ]] tee .git/hooks/pre-commit",
    "if [[ -n x ]] sh -c 'rm .git/hooks/pre-commit'",
    "if [[ -n x ]] cd .git/hooks; rm pre-commit",
    "if [[ -n x ]] git commit --no-verify -m x",
    "if [[ -n x ]] git -c core.hooksPath=/dev/null commit -m x",
    "if [[ -n x ]] git config core.hooksPath /dev/null",
    "if [[ -n x ]] git -c core.pager=bash log",
    "if [[ -n x ]] sqlite3 x.db < docs/a.md",
    "if [[ -n x ]] unset SCOUT_MODE",
]

MUST_PASS = [
    "[[ a < b ]]",
    "[[ a > b ]]",
    "[[ -f x && -n y ]]",
    "[[ x == (a|b) ]]",
    "[[ $x =~ re ]] && echo ok",
    "[[ $x =~ ([0-9]+) ]] && echo ok",
    "[[ $x =~ ^(a|b)+$ ]] && echo ok",
    "[[ $x == *[[:space:]]* ]] && echo ok",
    "[[ (-n x || -n y) && -n z ]] && echo ok",
    '[[ -n "$(echo a)" && -z ${x:-} ]] && echo ok',
    "[[ -n `echo a` ]] && echo ok",
    '[[ "$x" == "]]" ]] || echo ok',
    "if [[ -n x ]]; then echo ok; fi",
    "if [[ -n x ]]\nthen\n  echo ok\nfi",
    "if [[ -n x ]] then echo ok; fi",
    "if [[ -n x ]] echo ok",
    "if [[ -f docs/a.md ]] cat docs/a.md",
    "while [[ -n x ]] { echo ok; break }",
    "while [[ -n x ]]; do echo ok; break; done",
    "[[ -n x ]] || { echo no; exit 1; }",
    "{ [[ -n x ]]; } && echo ok",
    "([[ -n x ]]) && echo ok",
    "f() { [[ -n x ]]; }; f && echo ok",
    "[[ -n x ]] 2>/dev/null && echo ok",
    "x=$([[ -n a ]] && echo b); echo $x",
    "for f in docs/*.md; do [[ -f $f ]] || continue; cat $f; done",
    "while read -r l; do [[ $l == \\#* ]] && continue; echo $l; done < docs/a.md",
    "bash -c 'if [[ -n x ]] then echo ok; fi'",
    # brackets that are no test
    "echo '[[wikilink]] cat'",
    "[[ -n x ]] && echo 'see [[note]] and ]] too'",
    "sed -n 's/[[:space:]]*x//p' docs/a.md",
    "cat <<'EOF'\n[[ a note's link ]] cat\nEOF",
    "cat > docs/o <<EOF\nsee [[ a link\nEOF",
    "python3 - <<'PY'\nx = [[\n 1, 2], [3]]\nPY",
    "python3 -c 'x = [[ 1, 2], [3]]'",
    "if [ -n x ]; then echo ok; fi",
    "(( 1 < 2 )) && echo ok",
]


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A home with a vault at ``~/Vault`` holding a stand-in note at ``knowledge-base/projects/n.md``."""
    h = tmp_path / "home"
    v = h / "Vault"
    for rel in (_NOTE, "docs/a.md", "docs/b.txt", ".git/hooks/pre-commit", ".git/config"):
        (v / rel).parent.mkdir(parents=True, exist_ok=True)
        (v / rel).write_text("x\n")
    (v / "scout-config.yaml").write_text("user: {}\n")
    monkeypatch.setenv("SCOUT_DATA_DIR", str(v))
    return h.resolve()


def _run(home: Path, command: str):
    full = {**RUN, "HOME": str(home)}
    return gate.run(stdin=_payload("Bash", {"command": command}, home / "Vault"), env=full)


@pytest.mark.parametrize("command", [*MUST_DENY, *IN_DOUBT])
def test_a_read_after_a_test_is_denied(home: Path, command: str) -> None:
    _denied(_run(home, command))


@pytest.mark.parametrize("command", WRITES_DENIED)
def test_a_write_after_a_test_is_denied(home: Path, command: str) -> None:
    _denied(_run(home, command))


@pytest.mark.parametrize("command", MUST_PASS)
def test_ordinary_tests_are_allowed(home: Path, command: str) -> None:
    assert _run(home, command) is None


_ZSH = shutil.which("zsh", path="/bin:/usr/bin")


@pytest.mark.skipif(_ZSH is None, reason="no zsh")
@pytest.mark.parametrize("command", MUST_DENY)
def test_each_denied_read_really_reads_the_note_in_zsh(tmp_path: Path, command: str) -> None:
    note = tmp_path / _NOTE
    note.parent.mkdir(parents=True)
    note.write_text(_STAND_IN)
    (tmp_path / "docs").mkdir()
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
    assert _STAND_IN.strip() in done.stdout + done.stderr


@pytest.mark.parametrize(
    ("command", "written", "in_doubt"),
    [
        ("if [[ -n x ]] cat f", "if [[ -n x ]] ;cat f", False),
        ("if [[ -n x ]]\tcat f", "if [[ -n x ]]\t;cat f", False),
        ("if [[ a ]] [[ b ]] cat f", "if [[ a ]] ;[[ b ]] ;cat f", False),
        ("if [[ a ]] 2>&1 >x cat f", "if [[ a ]] 2>&1 >x ;cat f", False),
        ("if {[[ a ]]} cat f", "if {[[ a ]];} cat f", False),
        # a separator, a closing parenthesis or the end follows already
        ("[[ a ]]", "[[ a ]]", False),
        ("[[ a ]] && b", "[[ a ]] && b", False),
        ("[[ a ]] 2>/dev/null; b", "[[ a ]] 2>/dev/null; b", False),
        ("([[ a ]]) | b", "([[ a ]]) | b", False),
        ("[[ a ]]\nb", "[[ a ]]\nb", False),
        # words that are no test's
        ("echo ]] b", "echo ]] b", False),
        ("echo '[[ a ]] b'", "echo '[[ a ]] b'", False),
        ("ls [[:alpha:]]* b", "ls [[:alpha:]]* b", False),
        # in doubt: inside what the test opened, after its end, redirects that don't read, and no end at all
        ("[[ x == (a ]] b) ]] c", "[[ x == (a ]] ;b) ]] ;c", True),
        ("[[ a ]] && echo ]] b", "[[ a ]] && echo ]] ;b", True),
        ("[[ a ]] > $(b c) d", "[[ a ]] > $;(b c) d", True),
        ("[[ a ; b", "[[ a ; b", True),
    ],
)
def test_a_test_is_followed_by_a_separator(
    monkeypatch: pytest.MonkeyPatch, command: str, written: str, in_doubt: bool
) -> None:
    monkeypatch.setitem(live_run._STATE, "unparsed", False)
    assert live_run._zsh_tests(command) == written
    assert live_run._STATE["unparsed"] is in_doubt


def test_finding_the_tests_is_linear() -> None:
    """One pass: four times the text takes about four times as long, not sixteen. The bound is the growth, not a
    clock: a shared CI runner is several times slower than a laptop."""

    def seconds(text: str) -> float:
        best = float("inf")
        for _ in range(3):
            started = time.perf_counter()
            live_run._zsh_tests(text)
            best = min(best, time.perf_counter() - started)
        return best

    for shape in ("[[ a ]] b; ", "[[ a ]] >x >y b; ", "[[ ( a ", "[[ a ]] " + ">x "):
        small, large = seconds(shape * 2000), seconds(shape * 8000)
        assert large < 8 * small + 0.05, (shape, small, large)
