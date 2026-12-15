"""A runner's words are read as the shell leaves them, not as written.

The gate finds the program a runner (``nice``, ``env``, ``timeout``, ``xargs``, ``find -exec``…) runs by counting past
its options and their values. An unquoted expansion that is empty is no word at all, so in ``X=; nice -n $X 5 cat n``
nice takes ``5`` as its value and runs ``cat``, while the gate counted ``$X`` as the value and judged a program named
``5``. The same count goes wrong where the shell empties part of an option (``-n$X``), makes several words of one
(``X="5 cat"``, ``{5,cat}``), or drops a pattern that matches nothing. Each such word is now judged every way the shell
may read it, and the command is refused when any of them is (scout.kb.runner_words).

The refused forms were run in macOS's bash and zsh with a harmless stand-in as the program: each ran it in one or
both, but for those whose runner wasn't there to try (GNU's ``nice --adjustment`` under that name, ``fd``, ``flock``)
and ``sudo``, which weren't run.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from scout.kb import live_run, runner_words
from tests.unit.test_hooks_kb_read_gate import _decision, _denied, vault  # noqa: F401

SQL = "sqlite3 -init docs/a.sql"  # refused as a program, whatever it is given: an option file it runs

# Each way a word may be gone, by what comes before the command and the word itself.
GONE = [
    ("X=; ", "$X"),
    ("X=; ", "${X}"),
    ("X=; ", "${X:-}"),
    ("X=; ", "$X$X"),
    ("", "$UNSET"),
    ("", "$(true)"),
    ("", "`true`"),
    ("", "$@"),
    ("", '"$@"'),
    ("", "$*"),
    ("", "$1"),
]
# Each runner, with the word that may be gone at {} and the value that takes its place after it.
RUNNERS = [
    "nice -n {} 5 ",
    "nice --adjustment {} 5 ",
    "env -u {} FOO ",
    "timeout {} 5 ",
    "timeout -s {} KILL 5 ",
    "timeout -k {} 1 5 ",
    "echo a | xargs -n {} 1 ",
    "echo a | xargs -I {} R ",
    "stdbuf -o {} L ",
    "env nice -n {} 5 ",
    "nice -n 5 timeout {} 5 ",
    "command nice -n {} 5 ",
    "sudo -u {} alex ",
    "flock {} docs/lock ",
]

GONE_WORDS = [pre + runner.format(word) + SQL for runner in RUNNERS for pre, word in GONE]
GONE_IN_EXEC = [
    f"{pre}find docs -name a.md {action} nice -n {word} 5 {SQL} \\;"
    for action in ("-exec", "-execdir", "-ok")
    for pre, word in GONE
] + [f"{pre}fd . docs -x nice -n {word} 5 {SQL}" for pre, word in GONE]

# What the program is, once it is the one that runs: a KB read, and each other family the gate judges by program.
PROGRAMS = [
    "cd action-items; X=; nice -n $X 5 cat context/a.md",
    "cd action-items; X=; nice -n $X 5 ls -R ..",
    "cd action-items; X=; echo context/a.md | xargs -n $X 1 cat",
    "cd action-items; X=; env -u $X FOO cat context/a.md",
    "X=; nice -n $X 5 grep -r x .",
    "X=; timeout $X 5 grep -r x .",
    "X=; nice -n $X 5 tar cf x.tar .",
    "X=; nice -n $X 5 sh <<< 'cat knowledge-base/people.md'",
    "X=; env -u $X FOO nohup sleep 1",
    "X=; env -u $X FOO git commit --no-verify -m m",
    "X=; uv run --with $X foo grep -r x .",
]

# The other ways the shell makes other words of one.
OTHER_SHAPES = [
    f"X=; nice -n$X 5 {SQL}",
    f'X=; nice -n"$X" 5 {SQL}',
    f'X=; nice "-n$X" 5 {SQL}',
    f"X=n; nice -$X 5 {SQL}",
    f"X=; env -u$X FOO {SQL}",
    f"X=; echo a | xargs -I$X R {SQL}",
    f"X=; timeout --signal$X KILL 5 {SQL}",
    'X="5 sqlite3"; nice -n $X -init docs/a.sql',
    'X="5 sqlite3 -init"; nice -n $X docs/a.sql',
    'X="5 sqlite3"; nice -n${X} -init docs/a.sql',
    'X="1 sqlite3"; env A=$X -init docs/a.sql',
    "nice -n ${X:-5 sqlite3} -init docs/a.sql",
    "nice -n {5,sqlite3} -init docs/a.sql",
    f"nice -n {{,}} 5 {SQL}",
    f"shopt -s nullglob; nice -n nosuch* 5 {SQL}",
    f"X=; nice -n ${{X:- }} 5 {SQL}",
    f"X=abc; nice -n $X[2,1] 5 {SQL}",
    f"X=; nice -n $X $X 5 {SQL}",
    f"X=; nice -n $X 5 timeout $X 5 {SQL}",
    f"X=; nice -n $X 5 env -u $X FOO {SQL}",
    # nested: a child shell, eval, a function's missing argument, a loop's empty word
    f"X=; sh -c 'nice -n $X 5 {SQL}'",
    f"X=5; sh -c 'nice -n $X 5 {SQL}'",  # not exported: the child's X is empty
    f"eval 'nice -n $X 5 {SQL}'",
    f"f(){{ nice -n $1 5 {SQL}; }}; f",
    f"for X in ''; do nice -n $X 5 {SQL}; done",
    # set, but maybe not: an assignment that may not run, or ran elsewhere
    f"[ -f x ] && X=5; env -u $X FOO {SQL}",
    f"if [ -f x ]; then X=5; fi; env -u $X FOO {SQL}",
    f"false && {{ true; X=5; }}; env -u $X FOO {SQL}",
    f"( X=5 ); env -u $X FOO {SQL}",
    f"X=5 | true; env -u $X FOO {SQL}",
    f"X=5 & env -u $X FOO {SQL}",
    f"f(){{ X=5; }}; env -u $X FOO {SQL}",
    f"X=5; unset X; env -u $X FOO {SQL}",
    f"X=5; IFS=5; nice -n$X 5 {SQL}",
    f"X=' '; env -u $X FOO {SQL}",
    f"env -u $X FOO {SQL}; X=5",
    f"X=FOO; for i in 1 2; do env -u $X FOO {SQL}; X=; done",  # set, and emptied before the loop's next pass
    f"X=FOO; for i in 1 2; do env -u $X FOO {SQL}; . docs/vars.sh; done",
    # another part of the same find that can't run says nothing about this one
    f"X=; find docs -name a.md -exec nice -n $X 5 {SQL} \\; -exec nice -n ls ls \\;",
    f"X=; find docs -name a.md -exec nice -n ls ls \\; -exec nice -n $X 5 {SQL} \\;",
]

# What only file_runners refuses (`rg --pre bash` runs each file it searches), behind each runner; Homebrew's g-names
# and busybox's applets too.
RUN_FILES = [
    "X=; nice -n $X 5 rg --pre bash x docs",
    "nice -n $(true) 5 rg --pre bash x docs",
    "X=; env -u $X FOO rg --pre bash x docs",
    "X=; stdbuf -o $X 0 rg --pre bash x docs",
    "X=; gnice -n $X 5 rg --pre bash x docs",
    "X=; genv -u $X FOO rg --pre bash x docs",
    "X=; gtimeout -k $X 5 5 rg --pre bash x docs",
    "X=; busybox nice -n $X 5 rg --pre bash x docs",
    "X=; echo a | xargs -n $X 1 rg --pre bash x docs",
    "find docs -exec nice -n ${X:-} 5 rg --pre bash x {} \\;",
    "X=; nice -n $X 5 man -P bash ./page",
    "X=; LESSOPEN='|bash %s' nice -n $X 5 less docs/a.md",
    "X=; nice -n $X 5 env a.b=1 rg x docs",  # which word env runs, only once the shift shows it
    "X=; . docs/vars.sh; nice -n $X 5 rg x docs",
    "nice -n `true` 5 rg --pre bash x docs",
    # words that end one -exec and start another: which part changed is unsure, so nothing is left out
    r"find docs -exec nice -n {5,\;,-exec,sqlite3} -init docs/a.sql \;",
    r"X='5 sqlite3 -init docs/a.sql ; -exec nice -n'; find docs -exec nice -n $X 5 ls \;",
]

MUST_DENY = [*GONE_WORDS, *GONE_IN_EXEC, *PROGRAMS, *OTHER_SHAPES, *RUN_FILES]

# An ordinary command whose runner is given a variable: the shifted reading is one the runner refuses to start
# (`timeout scripts/scoutctl kb …`: no duration), harmless, or can't happen (the variable is set, or quoted).
MUST_PASS = [
    "timeout $T scripts/scoutctl kb read knowledge-base/people.md",
    "timeout ${T:-30} scripts/scoutctl kb read knowledge-base/people.md",
    "timeout $(( 30 )) scripts/scoutctl kb read knowledge-base/people.md",
    'timeout "$T" scripts/scoutctl kb read knowledge-base/people.md',
    "timeout -k $K 30 scripts/scoutctl kb read knowledge-base/people.md",
    "timeout -k 5 $T scripts/scoutctl kb read knowledge-base/people.md",
    "timeout -s $S 30 scripts/scoutctl kb read knowledge-base/people.md",
    "T=30; timeout $T scripts/scoutctl kb read knowledge-base/people.md",
    "T=30 && timeout $T scripts/scoutctl kb read knowledge-base/people.md",
    "nice -n $N scripts/scoutctl kb read knowledge-base/people.md",
    "nice -n$N scripts/scoutctl kb read knowledge-base/people.md",
    "nice -$N scripts/scoutctl kb read knowledge-base/people.md",
    "N=5; nice -n $N scripts/scoutctl kb read knowledge-base/people.md",
    "nice -n $N timeout 30 scripts/scoutctl kb read knowledge-base/people.md",
    "nice -n 5 timeout $T scripts/scoutctl kb read knowledge-base/people.md",
    "echo projects/a.md | xargs -n $N scripts/scoutctl kb read",
    "echo projects/a.md | xargs -P $P -n 1 scripts/scoutctl kb read",
    "P=4; echo projects/a.md | xargs -P$P -n 1 scripts/scoutctl kb read",
    "find docs -name a.md -exec timeout $T wc -l {} \\;",
    "find docs -name a.md -exec timeout $T scripts/scoutctl kb read {} \\; -exec echo {} \\;",
    "for f in docs/a.md docs/b.md; do timeout $T wc -l $f; done",
    "M=0; for f in a b; do stdbuf -o $M scripts/scoutctl kb read knowledge-base/people.md; done",
    "timeout $T git status",
    "X=; nice -n $X 5 rg x docs",
    "timeout $T rg x docs/a.md",
    "timeout $T grep -rn x docs",
    "gtimeout $T scripts/scoutctl kb read knowledge-base/people.md",
    "echo docs/a.md | xargs -n $N rg x --",
    "timeout $T less docs/a.md",
    "timeout $T git commit -m m docs/a.md",
    "nice -n $N python3 scripts/recurring-task-status.py --json",
    "timeout $T make test",
    "V=FOO; stdbuf -o $V scripts/scoutctl kb read knowledge-base/people.md",
    'stdbuf -o "$M" scripts/scoutctl kb read knowledge-base/people.md',
    "U=alex; N=4; nice -n $N ls docs",
    # a number, whatever the variable holds, or a plain `$`: always one word
    "X=; env -u ${#X} FOO sqlite3 -init docs/a.sql",
    "X=; env -u $#$X FOO sqlite3 -init docs/a.sql",
    "nice -n $((1+1)) scripts/scoutctl kb read knowledge-base/people.md",
    "env -u a$ ls docs",
    "env A=1 B=2 C=3 D=4 E=5 F=6 G=7 H=8 I=9 nice -n $N ls docs",
    "nice -n '$X' 5 sqlite3 -init docs/a.sql",  # quoted: nice gets the text `$X`, and runs nothing
    'X=; nice -n "$X" 5 sqlite3 -init docs/a.sql',  # an empty argument, not a missing one: nice refuses it
]


@pytest.mark.parametrize("command", MUST_DENY)
def test_the_program_a_runner_runs_is_judged_however_its_words_expand(vault: Path, command: str) -> None:  # noqa: F811
    _denied(_decision(vault, "Bash", {"command": command}))


@pytest.mark.parametrize("command", MUST_PASS)
def test_an_ordinary_runner_given_a_variable_still_runs(vault: Path, command: str) -> None:  # noqa: F811
    assert _decision(vault, "Bash", {"command": command}) is None


def test_the_controls_are_refused_as_they_were(vault: Path) -> None:  # noqa: F811
    """With the word left out, each runner's command is one the gate already refused: what the shifted one becomes."""
    for runner in RUNNERS:
        _denied(_decision(vault, "Bash", {"command": runner.format("").replace("  ", " ") + SQL}))


def test_too_many_readings_are_refused(vault: Path) -> None:  # noqa: F811
    command = "env " + " ".join(f"-u $V{i}" for i in range(12)) + " ls docs"
    assert live_run.denied_word("too_many") in _denied(_decision(vault, "Bash", {"command": command}))


@pytest.mark.parametrize("word", ["$A$B$C$D$E$F$G", "{$A,$B,$C,$D,$E,$F,$G,$H}"])
def test_a_word_with_too_many_texts_is_refused(vault: Path, word: str) -> None:  # noqa: F811
    _denied(_decision(vault, "Bash", {"command": f"env -u {word} ls docs"}))


def test_words_without_their_shielded_twins_are_read_as_they_are() -> None:
    assert runner_words.readings(["nice", "-n", "$X", "5", "ls"], []) == [(["nice", "-n", "5", "ls"],) * 2]
