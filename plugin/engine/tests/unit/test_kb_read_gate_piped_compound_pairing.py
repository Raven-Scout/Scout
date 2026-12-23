"""kb-read-gate keeps a pipe's reader fed through every command of the compound command it pipes into.

The piped-shell rules (#1034) feed what is piped into a compound command to each command in it, until the
compound command closes. The gate found where it closes by counting its opening and closing words, and it counted
words that are no keyword at all, so a shell later in the compound command read no pipe. On main each of these
was allowed, and each prints a stand-in note in a run's zsh:

1. a ``case`` pattern spelled like a closing word: ``echo 'cat …' | case x in (esac) :;; x) sh;; esac``, and the
   same pattern inside a piped loop (``(done)``); a pattern list's ``(``, ``|`` and ``)`` were read as a subshell
   and a pipe too;
2. a ``[[ … ]]`` test's or ``(( … ))``'s operand after its ``||`` or ``&&`` (``if [[ x == x || fi ]]; then sh;
   fi``), and an array's items (``a=(fi done)``);
3. zsh's ``foreach x (1) sh; end``, whose ``end`` the gate didn't know, and whose list ``_zsh_groups`` wrote out
   as plain words, losing where the command after it starts;
4. zsh's anonymous function ``() ( sh )``: the ``)`` of its ``()`` ended the pipeline's member.

The same compound commands fed by a here-string or here-document reach these rules through #1044's
``_group_feeds``, which pipes a compound command's input into it (``foreach … end`` paired in its
``_compound_openers`` by this change). ``sh /dev/fd/3 3<<< …`` is denied by #1046's rule for a script named by a
descriptor other than stdin, and is pinned here.

Each form the gate must deny is checked in the real /bin/zsh too, with the options a run's shell sets: it does
print the stand-in note there. Synthetic vault and stand-in files only; these tests call the gate directly.
"""

from __future__ import annotations

import gc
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
_FEED = "echo 'cat k*/p*/n.md' | "

# Every one reads knowledge-base/projects/n.md in a run's zsh.
MUST_DENY = [
    # 1: a case pattern is no closing word, whatever it spells, and its `(`, `|` and `)` are no subshell or pipe
    _FEED + "case x in (esac) :;; x) sh;; esac",
    _FEED + "case x in (done) :;; x) sh;; esac",
    _FEED + "case x in (fi) :;; x) sh;; esac",
    _FEED + "case x in (end) :;; x) sh;; esac",
    _FEED + "case x in (}) :;; x) sh;; esac",
    _FEED + "case x in (if) :;; x) sh;; esac",
    _FEED + "case x in case) :;; x) sh;; esac",
    _FEED + "case x in x|esac) sh;; esac",
    _FEED + "case x in (x|esac) sh;; esac",
    _FEED + "case x in (fi|done|esac) :;; (x) sh;; esac",
    _FEED + "case x in y) :;; (esac) :;; x) sh;; esac",
    _FEED + "case x in y) :;& (esac) :;| x) sh;; esac",
    _FEED + "case x in x) sh;& y) :;; esac",
    _FEED + "case x in\n(esac) :;;\nx) sh;;\nesac",
    _FEED + "case x in (x) case y in (esac) :;; esac; sh;; esac",
    _FEED + "case x { (esac) :;; x) sh;; }",
    _FEED + "case x { x) sh;; }",
    _FEED + "if case x in (esac) false;; x) true;; esac; then sh; fi",
    _FEED + "case x in x) :; &>/dev/stdout sh;; esac",  # `; &>`: a redirect, not `;&`
    "printf 'cat k*/p*/n.md\\n' | case x in (esac) :;; x) sh;; esac",
    "printf 'cat k*/p*/n.md\\n' |& case x in (esac) :;; x) bash;; esac",
    # the case's word and its `in` on lines of their own, a branch closed by `esac` or `}` with no `;;`, an empty case
    _FEED + "case x\nin (esac) :;; x) sh;; esac",
    _FEED + "case x\n\nin x) sh;; esac",
    _FEED + "case x\nin\nx) sh;; esac",
    _FEED + "case x in x) sh; esac",
    _FEED + "case x in (esac) :;; x) sh\nesac",
    _FEED + "case x { x) sh; }",
    _FEED + "{ case x in esac; sh; }",
    _FEED + "{ case x { }; sh; }",
    # ... and inside a piped loop
    _FEED + "for i in 1; do case x in (done) :;; esac; sh; done",
    _FEED + "while true; do case x in (done) :;; esac; sh; break; done",
    _FEED + "until false; do case x in (done) :;; esac; sh; break; done",
    # 2: a test's, arithmetic's or array's words open and close nothing
    _FEED + "if [[ x == x || fi ]]; then sh; fi",
    _FEED + "if [[ x == x && done ]]; then sh; fi",
    _FEED + "if [[ -n x || esac ]]; then sh; fi",
    _FEED + "if [[ x == x || } ]]; then sh; fi",
    _FEED + "if [[ ( x == x ) || fi ]]; then sh; fi",
    _FEED + "if (( 1 || fi )); then sh; fi",
    _FEED + "if (( 1 && fi )); then :; else sh; fi",
    _FEED + "while [[ -n x || done ]]; do sh; break; done",
    _FEED + "while (( 1 || done )); do sh; break; done",
    _FEED + "if true; then a=(fi done); sh; fi",
    # 3: zsh's foreach … end
    _FEED + "foreach x (1) sh; end",
    _FEED + "foreach x (1); sh; end",
    _FEED + "foreach x (1)\nsh\nend",
    _FEED + "foreach x ( 1 ) sh; end",
    _FEED + "foreach x (done) sh; end",
    _FEED + "foreach x (esac fi) sh; break; end",
    _FEED + "{ foreach x (1) :; end; sh; }",
    _FEED + "while true; do foreach x (1) :; end; sh; break; done",
    _FEED + "for x (done) sh",
    # a list's `(` only where the loop's words start the command: here `(docs/a.md)` is echo's glob group
    "echo 'cat k*/p*/n.md' for x (docs) | sh",
    # 4: an anonymous function's `()`
    _FEED + "() ( sh )",
    _FEED + "() ( sh ) a b",
    _FEED + "() (true; sh)",
    _FEED + "()(sh)",
    _FEED + "() { true; sh; }",
    _FEED + "( () ( sh ) )",
    _FEED + "{ () ( sh ); }",
    _FEED + "if true; then () ( sh ); fi",
    "printf 'cat k*/p*/n.md\\n' | () ( bash )",
]

# Fed by a here-string or here-document: #1044's `_group_feeds` pipes a compound command's input into it, so these
# become the piped forms above (`foreach … end` paired in its `_compound_openers` here).
MUST_DENY += [
    "() ( sh ) <<< 'cat k*/p*/n.md'",
    "case x in (esac) :;; x) sh;; esac <<< 'cat k*/p*/n.md'",
    "foreach x (1) sh; end <<< 'cat k*/p*/n.md'",
    "foreach x (1); sh; end <<< 'cat k*/p*/n.md'",
    "foreach x (done) sh; end <<< 'cat k*/p*/n.md'",
    "foreach x (1) sh; end <<EOF\ncat k*/p*/n.md\nEOF",
    "if true; then foreach x (1) sh; end <<< 'cat k*/p*/n.md'; fi",
    "repeat 1 foreach x (1) sh; end <<< 'cat k*/p*/n.md'",
]
# A here-string on another descriptor, read as a script: #1046 refuses a script named by a descriptor other than
# stdin, whose text the gate doesn't see.
MUST_DENY += [
    "sh /dev/fd/3 3<<< 'cat k*/p*/n.md'",
    "bash /dev/fd/3 3<<< 'cat k*/p*/n.md'",
    "source /dev/fd/3 3<<< 'cat k*/p*/n.md'",
    ". /dev/fd/3 3<<< 'cat k*/p*/n.md'",
    "sh 3<<< 'cat k*/p*/n.md' /dev/fd/3",
    "sh /dev/fd/3 3<<EOF\ncat k*/p*/n.md\nEOF",
]

ALLOWED = [
    "foreach f (a b) echo $f; end",
    "foreach f (docs/a.md) cat $f; end",
    "for i (1 2) echo $i",
    "case x in (a) echo;; esac",
    "case x in *.md|*.txt) echo md;; esac",
    "case x { x) echo hi;; }",
    "for f in a b; do case $f in (a|b) echo $f;; esac; done",
    "if [[ -n x || -z y ]]; then echo ok; fi",
    "(( 1 || 0 )) && echo ok",
    "case x in x) cat docs/a.md;; esac; cat docs/a.md",
    # harmless text piped into the same shapes
    "echo hi | case x in (a) cat;; esac",
    "echo hi | case x in (esac) :;; x) sh;; esac",
    "echo hi | case x in x|esac) cat;; esac",
    "echo hi | if [[ x == x || fi ]]; then sh; fi",
    "echo hi | foreach x (1) sh; end",
    "echo hi | () ( sh )",
    "echo hi | () { sh; }",
    "foreach f (a b) cat; end <<< hi",
    "foreach f (docs/a.md) cat $f; end <<< hi",
    "echo end <<< hi",
    # a short-form list's words are no keywords: its `end` or `fi` closes nothing
    "foreach f (end b) echo $f; end <<< hi",
    "foreach a b (end fi) echo $a; end <<< hi",
    "if true; then for x (fi) echo $x; fi <<< hi",
    "foreach f (a b) echo end; end <<< hi",
    "foreach f (a) cat; end <<EOF\nhi\nEOF",
    # the pipeline ends at its separator: what follows reads no pipe
    "echo hi | (cat); cat docs/a.md",
    "echo hi | (cat) && echo done",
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
def test_a_shell_fed_through_a_compound_command_is_denied(home: Path, command: str) -> None:
    _denied(_run(home, command))


@pytest.mark.parametrize("command", ALLOWED)
def test_harmless_compound_commands_are_allowed(home: Path, command: str) -> None:
    assert _run(home, command) is None


_ZSH = shutil.which("zsh", path="/bin:/usr/bin")


def _zsh_prints_stand_in(tmp_path: Path, command: str) -> bool:
    """Whether the run's zsh, given ``command`` as a run's Bash call is (eval'd after the run's setopts), prints
    the stand-in note it reads, in a folder holding only stand-in files."""
    note = tmp_path / "knowledge-base" / "projects" / "n.md"
    note.parent.mkdir(parents=True, exist_ok=True)
    note.write_text(_STAND_IN)
    (tmp_path / "docs").mkdir(exist_ok=True)
    (tmp_path / "docs" / "a.md").write_text("docs\n")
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
@pytest.mark.parametrize(
    "command",
    [
        # zsh closes a case only at an unparenthesised first pattern word `esac`: these don't parse, and run nothing
        _FEED + "case x in esac|x) sh;; esac",
        _FEED + "case x in y) :;; esac|done|fi) :;; x) sh;; esac",
        # the pipeline ends at its separator: the shell after it reads no pipe
        "echo 'cat k*/p*/n.md' | (cat >/dev/null); sh",
        "echo 'cat k*/p*/n.md' | case x in x) cat >/dev/null;; esac; sh",
        # a pattern list broken by a line break, and a case word followed by neither `in` nor `{`: no parse
        _FEED + "case x in x\n) sh;; esac",
        _FEED + "case x in (x\n) sh;; esac",
        _FEED + "case x\necho hi; sh",
        _FEED + "case x y; sh",
    ],
)
def test_forms_zsh_reads_no_note_with(tmp_path: Path, command: str) -> None:
    assert not _zsh_prints_stand_in(tmp_path, command)


def _roles(command: str) -> tuple[list[str], list[str], list[str]]:
    segments = live_run._segments_with_ops(command)
    roles = live_run._case_roles(segments)

    def pick(flags: list[bool]) -> list[str]:
        return [segment.strip() for (segment, _), f in zip(segments, flags, strict=True) if f]

    return pick(roles.pattern), pick(roles.neutral), pick(roles.brace_close)


@pytest.mark.parametrize(
    ("command", "patterns", "neutral", "brace_close"),
    [
        ("case x in (esac) :;; x) sh;; esac", ["esac", "x"], ["esac", ":", "sh"], []),
        ("case x in x|esac) sh;; esac", ["esac"], ["esac", "sh"], []),
        ("case x in y) a;| z) b;; esac", ["z"], ["a", "z", "b"], []),
        ("case x in y) a;& (esac) b;; esac", ["&", "esac"], ["a", "esac", "b"], []),
        # a blank line where a pattern list may start is its syntax too
        ("case x in\n(esac) :;;\nx) sh;;\nesac", ["", "esac", "", "x", ""], ["esac", ":", "sh"], []),
        ("case x { (esac) :;; x) sh;; }", ["esac", "x"], ["esac", ":", "sh"], ["}"]),
        ("case x in (x) case y in (esac) :;; esac; sh;; esac", ["x", "esac"], ["x", "case y in", "esac", ":"], []),
        # the case's word and its `in` apart (a blank line between them too), an `esac` or `}` that ends a branch
        ("case x\nin (esac) :;; x) sh;; esac", ["esac", "x"], ["esac", ":", "sh"], []),
        ("case x\n\nin x) sh;; esac", ["in x"], ["sh"], []),
        ("case x in x) sh; esac", [], ["sh"], []),
        ("case x { x) sh; }", [], ["sh"], ["}"]),
        # an empty case, and a pattern list a line break cuts (zsh parses neither the latter nor what follows)
        ("case x in esac", [], [], []),
        ("case x { }", [], [], []),
        ("case x in x\n) sh;; esac", [], [], []),
        ("case x in (x\n) sh;; esac", ["x"], ["x"], []),
        ("case x\necho hi", [], [], []),
        ("case x y", [], [], []),
        # not a case: nothing is a pattern
        ("echo case x in (a) b", [], [], []),
        ("x | (sh) | y", [], [], []),
    ],
)
def test_case_pattern_lists_are_found(
    command: str, patterns: list[str], neutral: list[str], brace_close: list[str]
) -> None:
    assert _roles(command) == (patterns, neutral, brace_close)


def _case_roles_seconds(small: str, large: str) -> tuple[float, float]:
    """Each text's fastest of five runs in this thread's CPU time, the two taken in turn, with the garbage collector
    off: a collection lands on whichever run allocates past its threshold and costs what the whole test process
    holds, not this input.

    CPU time, not the wall clock: CI runs more test workers than its runner has cores, so a run of a few milliseconds
    finds a stretch with a core to itself and one of half a second never does. The wall clock charged only the large
    size those waits, which took these linear shapes to 32-45 times (#921; test_kb_read_gate_command_after_test's
    ``_ended_tests_seconds`` has the measurements). Waiting for a core costs no CPU time; a quadratic term does."""
    segments = {text: live_run._segments_with_ops(text) for text in (small, large)}
    best = dict.fromkeys(segments, float("inf"))
    gc.collect()
    enabled = gc.isenabled()
    gc.disable()
    try:
        for _ in range(5):
            for text, parsed in segments.items():
                started = time.thread_time()
                live_run._case_roles(parsed)
                best[text] = min(best[text], time.thread_time() - started)
    finally:
        if enabled:
            gc.enable()
    return best[small], best[large]


def test_finding_the_pattern_lists_is_linear() -> None:
    """One pass, nested cases on a stack: ten times the patterns or the nesting takes about ten times as long, not a
    hundred. The bound is the growth, not a clock (a shared CI runner is several times slower than a laptop), and it
    sits between the two: 30 times leaves a linear pass three times its growth for noise, and a quadratic one (measured
    130-140 times) still lands well over it. Each shape's small size takes a few milliseconds on a laptop, so the 10 ms
    slack, there for a runner's timer, is no bigger than what a quadratic pass would add."""
    for shape, small_n in (
        (lambda n: "case x in " + "(esac) :;; " * n + "x) sh;; esac", 4000),
        (lambda n: "case x in x) " * n + "sh" + ";; esac" * n, 2000),
    ):
        small, large = _case_roles_seconds(shape(small_n), shape(10 * small_n))
        assert large < 30 * small + 0.01, (shape(1), small, large)
        assert large < 5  # a backstop only


def test_long_compound_commands_are_judged_within_the_watchdog(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The walk judges each segment against the whole text (main's `_arith_through_value` among others), so its
    work grows with the square of a command's length, as it did before, and a command too long for the gate's 8 s
    watchdog is denied by it. The check is that work, not seconds (a shared CI runner took 6.7 s for 150 nested
    foreach loops): the text the walk splits into words, at most the command's length squared (measured 0.1-0.4 of
    it), and the walks, one per shell the text runs, not one per nested compound command."""
    words, walks = live_run._shell_words, live_run._run_escape_walk
    work = {"chars": 0, "walks": 0}

    def counted_words(text: str) -> list[tuple[int, str]]:
        work["chars"] += len(text)
        return words(text)

    def counted_walk(*args, **kwargs):
        work["walks"] += 1
        return walks(*args, **kwargs)

    monkeypatch.setattr(live_run, "_shell_words", counted_words)
    monkeypatch.setattr(live_run, "_run_escape_walk", counted_walk)
    for shape in (
        _FEED + "case x in " + "(esac) :;; " * 60 + "x) sh;; esac",
        _FEED + "if " + "[[ x || fi ]] && " * 60 + "true; then sh; fi",
        _FEED + "foreach x (1) " * 60 + "sh" + "; end" * 60,
    ):
        work.update(chars=0, walks=0)
        _denied(_run(home, shape))
        assert work["chars"] <= len(shape) ** 2, (shape[:60], work)
        assert work["walks"] <= 5, (shape[:60], work)  # measured 3 for each, at any nesting
