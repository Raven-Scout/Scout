"""A runner's words are read as the shell leaves them, not as written.

The gate finds the program a runner (``nice``, ``env``, ``timeout``, ``xargs``, ``find -exec``…) runs by counting past
its options and their values. An unquoted expansion that is empty is no word at all, so in ``X=; nice -n $X 5 cat n``
nice takes ``5`` as its value and runs ``cat``, while the gate counted ``$X`` as the value and judged a program named
``5``. The same count goes wrong where the shell empties part of an option (``-n$X``), makes several words of one
(``X="5 cat"``, ``{5,cat}``), or drops a pattern that matches nothing. Each such word is now judged every way the shell
may read it, and the command is refused when any of them is (scout.kb.runner_words).

The refused forms were run in macOS's bash and zsh with a harmless stand-in as the program: each ran it in one or
both, but for those whose runner wasn't there to try (GNU's ``nice --adjustment`` under that name, ``fd``, ``flock``),
``sudo``, and MAYBE_SET, PRINTED, ARGUMENTS_ELSEWHERE, SET_BESIDE_A_REDIRECT and MOVES, which weren't run for this file.
The gate refused 16 of MUST_DENY before this too (a program it doesn't know, say); they hold it to that.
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

# A value of two words, the second the program, under every form that names it: bash splits an unquoted one, zsh one
# it is told to (`$=X`), and both give an array's words one by one.
OPTS = "-init docs/a.sql"
SPLIT_FORMS = [
    "${X:-1}",
    "${X-}",
    "${X:=1}",
    "${X:?no}",
    "${X:+$X}",
    "${X#y}",
    "${X:0}",
    "${X/y/z}",
    "${Z:-$X}",
    "${Z:-${X:-1}}",
    "${Z:=$X}",
    "$=X",
    "$~=X",
    "${=X}",
    '"$=X"',
    '"${=X}"',
    '"${(s: :)X}"',
]
SPLIT_VALUES = [
    *(f"X='5 sqlite3'; nice -n {form} {OPTS}" for form in SPLIT_FORMS),
    *(f"a=(5 sqlite3); nice -n {form} {OPTS}" for form in ("${a[@]}", '"${a[@]}"', "${a[*]}", "$a[@]", "${a[@]:0}")),
    f'a=(5 sqlite3); nice -n "${{a[@]:0:2}}" {OPTS}',
    f"a=(x 5 sqlite3); nice -n ${{a[@]:1}} {OPTS}",
    f"a=('5 sqlite3'); nice -n ${{a[0]}} {OPTS}",
    f"a[0]='5 sqlite3'; nice -n ${{a[0]}} {OPTS}",
    f"a=(5); a+=(sqlite3); nice -n ${{a[@]:0}} {OPTS}",
    f"X='5 sqlite3'; nice -n$=X {OPTS}",
    f"X='5,sqlite3'; nice -n ${{X//,/ }} {OPTS}",
    f"X='5 sqlite3'; Z=X; nice -n ${{!Z}} {OPTS}",
    f"Y=sqlite3; nice -n ${{Z:-5 $Y}} {OPTS}",
    f"nice -n 5${{IFS}}sqlite3 {OPTS}",
    # given in a way the gate doesn't work out, but the command shows
    f"X=a; X='5 sqlite3'; nice -n $X {OPTS}",
    f"X=5; X+=' sqlite3'; nice -n $X {OPTS}",
    f'X=5; X="$X sqlite3"; nice -n $X {OPTS}',
    f"X='5 sqlite3'; Y=${{X#z}}; nice -n $Y {OPTS}",
    f"printf -v X '5 sqlite3'; nice -n $X {OPTS}",
    f"read X <<< '5 sqlite3'; nice -n $X {OPTS}",
    f": ${{X:=5 sqlite3}}; nice -n $X {OPTS}",
    f"X=5\\ sqlite3; nice -n ${{X:-1}} {OPTS}",
    f"X=$'5\\x20sqlite3'; nice -n $X {OPTS}",
    f"X='5 sqlite3' sh -c 'nice -n $X {OPTS}'",
    f"env X='5 sqlite3' bash -c 'nice -n $X {OPTS}'",
]
# An argument of a function, a `sh -c` program or `set`, split or gone.
ARGUMENTS = [
    *(
        f"f(){{ nice -n {word} {OPTS}; }}; f '5 sqlite3'"
        for word in ("$1", "${1}", "${1:-5}", "$@", "$*", "$=1", "${@:1}")
    ),
    f"f(){{ nice -n $2 {OPTS}; }}; f a '5 sqlite3'",
    f"f(){{ shift; nice -n $1 {OPTS}; }}; f a '5 sqlite3'",
    f"f(){{ local t=$1; nice -n $t {OPTS}; }}; f '5 sqlite3'",
    f"f(){{ g \"$1\"; }}; g(){{ nice -n $1 {OPTS}; }}; f '5 sqlite3'",
    f"f(){{ set -- '5 sqlite3'; nice -n $1 {OPTS}; }}; f",
    f"X='5 sqlite3'; f(){{ nice -n $1 $2 {OPTS}; }}; f $X",
    f"X=; f(){{ $2 {OPTS}; }}; f $X 5 sqlite3",
    f"X=; f(){{ nice -n 5 $2 {OPTS}; }}; f $X 5 sqlite3",
    f"X=; f(){{ nice -n $1 $2 {OPTS}; }}; f $X 5 sqlite3",
    f"X=; f(){{ g $1 5 sqlite3; }}; g(){{ $2 {OPTS}; }}; f $X",
    f"sh -c 'nice -n $1 {OPTS}' _ '5 sqlite3'",
    f"bash -c 'nice -n ${{1:-5}} {OPTS}' _ '5 sqlite3'",
    f"X=; sh -c '$2 {OPTS}' _ $X 5 sqlite3",
    f"set -- '5 sqlite3'; nice -n $1 {OPTS}",
    f"set -- 5 sqlite3; nice -n $@ {OPTS}",
    f"x=ls; set -xA x {SQL}; $x",  # zsh's array, beside `set`'s arguments
]
# zsh's flags and patterns, GNU nice's last `-n`, and a variable emptied under another name.
SHELLS_OWN = [
    *(f"X=; nice -n {word} 5 {SQL}" for word in ("$~X", "$=X", "$^X", "$~~X", "$=~X", "${~X}", "${^X}")),
    f"setopt nullglob; nice -n <70-90> 5 {SQL}",
    f"setopt nullglob extendedglob; nice -n zz# 5 {SQL}",
    f"setopt nullglob extendedglob; nice -n ^* 5 {SQL}",
    f"X=; gnice -n $X foo -n 5 {SQL}",
    f"X=; gnice -n $X foo -5 {SQL}",
    f"X=; gnice --adjustment $X foo --adjustment=5 {SQL}",
    *(
        f"{name}=FOO; for i in 1 2; do env -u ${name} FOO {SQL}; {tied}=; done"
        for name, tied in (("PS2", "PROMPT2"), ("CDPATH", "cdpath"), ("PROMPT", "PS1"), ("FIGNORE", "fignore"))
    ),
    *(
        f"X=FOO; for i in 1 2; do env -u $X FOO {SQL}; {source} docs/vars.sh; done"
        for source in ("builtin .", "command .", "builtin source", "A=1 .")
    ),
]
# A variable set, but emptied by a trap, or set only in a loop that may run no times.
MAYBE_SET = [
    f"X=FOO; trap 'X=' DEBUG; env -u $X FOO {SQL}",
    f"X=FOO; f(){{ X=; }}; trap f DEBUG; env -u $X FOO {SQL}",
    f"X=FOO; TRAPDEBUG(){{ X=; }}; env -u $X FOO {SQL}",
    f"foreach i (); X=5; end; env -u $X FOO {SQL}",
    f"for i (); X=5; env -u $X FOO {SQL}",
    f"for i in; do X=5; done; env -u $X FOO {SQL}",
    f"repeat 0 X=5; env -u $X FOO {SQL}",
    f"while false; do X=5; done; env -u $X FOO {SQL}",
]

# A value the command shows a substitution prints.
PRINTED = [
    f"nice -n $(echo 5 sqlite3) {OPTS}",
    f"nice -n `echo 5 sqlite3` {OPTS}",
    f"nice -n $(printf '%s ' 5 sqlite3) {OPTS}",
    f"timeout $(echo 5 sqlite3) {OPTS}",
    f"X=$(echo 5 sqlite3); nice -n $X {OPTS}",
    f"X=$(printf '5 sqlite3'); nice -n $X {OPTS}",
    f"X=`echo 5 sqlite3`; nice -n $X {OPTS}",
    f"X=\"$(echo '5 sqlite3')\"; nice -n $X {OPTS}",
    f"X=$(true; echo 5 sqlite3); nice -n $X {OPTS}",
    f"X=$(echo 5; echo sqlite3); nice -n $X {OPTS}",
    f"X=$([ -d docs ] && echo 5 sqlite3 || echo 5); nice -n $X {OPTS}",
]
# An argument by another name (`$0`, zsh's `$argv`), in text a shell parses again, or run through a variable; and a
# function that has a runner's name.
ARGUMENTS_ELSEWHERE = [
    f"sh -c 'nice -n $0 {OPTS}' '5 sqlite3'",
    f"bash -c 'timeout ${{0}} {OPTS}' '5 sqlite3'",
    f"set -- 5 sqlite3; nice -n $argv {OPTS}",
    f"set -- 5 sqlite3; nice -n ${{argv[@]}} {OPTS}",
    f"f(){{ nice -n $argv {OPTS}; }}; f 5 sqlite3",
    f"f(){{ eval \"nice -n $1 {OPTS}\"; }}; f '5 sqlite3'",
    f"f(){{ sh -c \"nice -n ${{1}} {OPTS}\"; }}; f '5 sqlite3'",
    f'f(){{ eval "nice -n $@ {OPTS}"; }}; f 5 sqlite3',
    f"sh -c 'eval \"nice -n $1 {OPTS}\"' _ '5 sqlite3'",
    f"f(){{ local b=$2; $b {OPTS}; }}; X=; f $X 5 sqlite3",
    f'f(){{ b="$2"; "$b" {OPTS}; }}; X=; f $X 5 sqlite3',
    f"timeout(){{ $2 {OPTS}; }}; X=; timeout $X a sqlite3",
    f'xargs(){{ "$2" {OPTS}; }}; X=; xargs $X a sqlite3',
]
# A variable set beside a redirect: one that fails sets nothing.
SET_BESIDE_A_REDIRECT = [
    f"X=5 </nosuch; nice -n $X 5 {SQL}",
    f"X=5 2>/nosuch/x; nice -n $X 5 {SQL}",
]
MUST_DENY = [
    *MAYBE_SET,
    *GONE_WORDS,
    *GONE_IN_EXEC,
    *PROGRAMS,
    *OTHER_SHAPES,
    *RUN_FILES,
    *SPLIT_VALUES,
    *ARGUMENTS,
    *SHELLS_OWN,
    *PRINTED,
    *ARGUMENTS_ELSEWHERE,
    *SET_BESIDE_A_REDIRECT,
]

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
    # an ordinary value, or one whose blanks are elsewhere
    "T=$(( 60 * 2 )); timeout $T scripts/scoutctl kb read knowledge-base/people.md",
    "N=$(sysctl -n hw.ncpu); echo projects/a.md | xargs -P $N -n 1 scripts/scoutctl kb read",
    "T=30s; timeout ${T%s} scripts/scoutctl kb read knowledge-base/people.md",
    "T=10; [ -f docs/a.md ] && T=20; timeout $T scripts/scoutctl kb read knowledge-base/people.md",
    'M="hello world"; timeout 30 echo $M',
    "O='-n 5'; nice $O ls docs",
    'O=(-k 5 30); timeout "${O[@]}" ls docs',
    'f(){ timeout ${1:-30} scripts/scoutctl kb read "$2"; }; f 60 knowledge-base/people.md',
    "f(){ timeout $1 echo \"$2\"; }; f 60 'some message here'",
    'f(){ local t=$1; shift; timeout $t "$@"; }; f 30 ls docs',
    "sh -c 'timeout $1 wc -l \"$2\"' _ 30 'docs/a b.md'",
    "X=FOO; trap 'echo bye' EXIT; env -u $X FOO ls docs",
    "f(){ timeout 30 echo $1; }; f 'wait; sqlite3 -init docs/a.sql $X'",  # an operator in an argument is text
    "set -euo pipefail; timeout ${T:-30} scripts/scoutctl kb read knowledge-base/people.md",
    "sudo -u $U cat docs/a.md",  # sudo would be given docs/a.md to run: no program
    "stdbuf -o $M cat docs/a.md",
    "nice -n $(echo 5) ls docs",
    "timeout $(echo 60) ls docs",
    'timeout $(echo "60 * 2" | bc) ls docs',
    'T=$(echo "$(date +%s) - 5" | bc); timeout $T ls docs',
    "T=$(echo $((60 * 2))); timeout $T ls docs",
    'T=$([ -n "$CI" ] && echo 60 || echo 30); timeout $T ls docs',
    "T=$(if [ -d docs ]; then echo 60; else echo 30; fi); timeout $T ls docs",
    "M=$(echo 'hello there'); timeout $(nproc) ls docs; echo \"$M\"",
    "T=5 2>/dev/null; timeout $T ls docs",
    "sh -c 'timeout $1 ls docs' 'a b' 5",
    'f(){ eval "timeout $1 ls docs"; }; f 5',
    "f(){ echo \"took $1\"; timeout 5 ls docs; }; f 'a b'",
    "f(){ local t=$1; timeout $t ls docs; }; f 5",
    'timeout(){ shift; "$@"; }; timeout 5 ls docs',
    'run(){ local c=$1; shift; $c "$@"; }; run ls docs',
]


@pytest.mark.parametrize("command", MUST_DENY)
def test_the_program_a_runner_runs_is_judged_however_its_words_expand(vault: Path, command: str) -> None:  # noqa: F811
    _denied(_decision(vault, "Bash", {"command": command}))


@pytest.mark.parametrize("command", MUST_PASS)
def test_an_ordinary_runner_given_a_variable_still_runs(vault: Path, command: str) -> None:  # noqa: F811
    assert _decision(vault, "Bash", {"command": command}) is None


IN = "cd ../../action-items &&"
CHILD_FOLDER = [
    f"cd docs/sub; sh -c '{IN} nice -n $1 context/a.md' _ '5 cat'",
    f"cd docs/sub; timeout 5 sh -c '{IN} nice -n $1 context/a.md' _ '5 cat'",
    f"cd docs/sub; printf '{IN} nice -n $1 context/a.md' | sh -s '5 cat'",
    f"cd docs/sub; find . -exec sh -c '{IN} nice -n $1 context/a.md' _ '5 cat' \\;",
    f"cd docs/sub; sh -c '{IN} shift && cat \"$1\"' _ x context/a.md",
    f"cd docs/sub; timeout 5 sh -c '{IN} shift && cat \"$1\"' _ x context/a.md",
    f"cd docs/sub; printf '{IN} shift && cat \"$1\"' | sh -s x context/a.md",
]


@pytest.mark.parametrize("command", CHILD_FOLDER)
def test_each_reading_of_a_childs_program_starts_in_its_folder(vault: Path, command: str) -> None:  # noqa: F811
    """A program read several ways (a split argument, a ``shift``): one reading's ``cd`` doesn't move the next. The
    folder exists, so the gate takes that ``cd`` as done."""
    (vault / "docs/sub").mkdir(parents=True)
    _denied(_decision(vault, "Bash", {"command": command}))


def test_a_childs_program_outside_the_kb_still_runs(vault: Path) -> None:  # noqa: F811
    (vault / "docs/sub").mkdir(parents=True)
    for script, args in (('shift && wc -l "$1"', "x a.md"), ("nice -n $1 a.md", "'5 cat'")):
        command = f"cd docs/sub; sh -c 'cd ../../docs && {script}' _ {args}"
        assert _decision(vault, "Bash", {"command": command}) is None


# Scripts whose `$1` is one argument before a `shift` and another after it: {cd} and {read} are what uses it.
MOVES = [
    "{cd}; shift; {read}",
    "{cd} && shift && {read}",
    "{cd}; shift 1; {read}",
    "shift; {cd}; shift; {read}",
    "{cd}; shift; shift; {read}",
    "{cd} && shift 2 && {read}",
    "n=2; {cd}; shift $n; {read}",
    "{cd}; [ $# -gt 1 ] && shift; {read}",
]
MOVED_IN = [
    "sh -c '{}' _ {}",
    "bash -c '{}' _ {}",
    "timeout 5 sh -c '{}' _ {}",
    "find {root} -exec sh -c '{}' _ {} \\;",
    "printf '{}' | sh -s {}",
    "f(){{ {}; }}; f {}",
]


def _moved(folder: str, note: str, start: str = "") -> list[str]:
    """Each script of :data:`MOVES` in each place of :data:`MOVED_IN`, given ``folder`` and ``note`` where it uses
    them."""
    out = []
    for n, moves in enumerate(MOVES):
        args = {3: f"x {folder} {note}", 4: f"{folder} x {note}", 5: f"{folder} x {note}", 6: f"{folder} x {note}"}
        for k, where in enumerate(MOVED_IN):
            cd = ("cd $1", 'cd "$1"', "pushd $1", "cd -- $1")[(n + k) % 4]
            read = ('wc -l "$1"', "head -3 $1")[k % 2]
            script, given = moves.format(cd=cd, read=read), args.get(n, f"{folder} {note}")
            # find has to start in a folder that is there, or it runs nothing: from docs/sub, that one
            out.append(start + where.format(script, given, root="." if start else "docs"))
    return out


@pytest.mark.parametrize("start", ["", "cd docs/sub; "])
def test_an_argument_is_read_where_it_stands_around_a_shift(vault: Path, start: str) -> None:  # noqa: F811
    """``cd $1; shift; cat $1`` reads its second argument in its first: no one number of arguments dropped from the
    start says so (second review of #1081)."""
    (vault / "docs/sub").mkdir(parents=True)
    up = "../../" if start else ""
    kept = "sh -c 'd=$1; shift; cd $d; cat $1' _ " + f"{up}action-items context/a.md"
    for command in [*_moved(f"{up}action-items", "context/a.md", start), start + kept]:
        assert _decision(vault, "Bash", {"command": command}) is not None, command
    for command in _moved(f"{up}docs", "a.md", start):
        assert _decision(vault, "Bash", {"command": command}) is None, command


def test_a_shift_past_the_arguments_moves_none(vault: Path) -> None:  # noqa: F811
    for script, args in (
        ("cd $1; shift 5; cat $2", "action-items"),
        ("shift; shift 5; cd $1; cat $2", "x action-items"),
    ):
        _denied(_decision(vault, "Bash", {"command": f"sh -c '{script}' _ {args} context/a.md"}))


def test_a_shift_in_a_loop_may_drop_any_number_of_arguments(vault: Path) -> None:  # noqa: F811
    loops = ("for i in 1 2; do shift; done", "while [ $1 = x ]; do shift; done", "repeat 2 shift")
    for script in (f"{loop}; cd $1; shift; wc -l $1" for loop in loops):
        for host in ("zsh -c '{}' _ {}", "f(){{ {}; }}; f {}"):
            command = host.format(script, "x x action-items context/a.md")
            _denied(_decision(vault, "Bash", {"command": command}))


def test_a_long_shift_loop_reads_each_text_once(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    """Each reading of a script is a text of its own, and every command word asks about all of them: read again each
    time, a loop over 30 files took longer than the gate has."""
    read: list[str] = []
    real = live_run._read_arith_facts
    monkeypatch.setattr(live_run, "_read_arith_facts", lambda text: (read.append(text), real(text))[1])
    files = " ".join(f"docs/{n}.md" for n in range(12))
    script = 't=$1; shift; while [ $# -gt 0 ]; do timeout $t wc -l "$1"; shift; done'
    assert _decision(vault, "Bash", {"command": f"sh -c '{script}' _ 5 {files}"}) is None
    assert len(read) > 12 and len(read) == len(set(read))


def test_a_text_the_gate_cant_read_marks_the_command_each_time_it_is_asked(monkeypatch) -> None:
    monkeypatch.setitem(live_run._STATE, "text_reads", {})
    monkeypatch.setitem(live_run._STATE, "unparsed", False)

    def read(text: str) -> str:
        live_run._STATE["unparsed"] = "odd" in text
        return text

    for text, marked in (("odd", True), ("plain", False), ("odd", True)):
        live_run._STATE["unparsed"] = False
        assert live_run._once(read, text) == text
        assert live_run._STATE["unparsed"] is marked
    live_run._once(read, "plain")
    assert live_run._STATE["unparsed"] is True  # what the command was marked before stays


def test_a_text_is_read_again_as_the_other_shell_reads_it(monkeypatch: pytest.MonkeyPatch) -> None:
    """A script is judged as zsh and as bash read it within one command: what one shell's reading found isn't the
    other's. Nor is what was found before bash's scan budget was spent."""
    monkeypatch.setitem(live_run._STATE, "text_reads", {})
    monkeypatch.setitem(live_run._STATE, "bash_scan", 0)
    read: list[tuple[str, bool]] = []

    def facts(text: str) -> bool:
        read.append((text, live_run._STATE["bash"]))
        return live_run._STATE["bash"]

    for bash in (False, True, False, True):
        monkeypatch.setitem(live_run._STATE, "bash", bash)
        assert live_run._once(facts, "x") is bash
    assert read == [("x", False), ("x", True)]
    monkeypatch.setitem(live_run._STATE, "bash_scan", live_run._MAX_BASH_SCAN + 1)
    live_run._once(facts, "x")
    assert len(read) == 3


@pytest.mark.parametrize("flag", live_run._ONCE_FLAGS)
def test_what_a_read_marks_the_command_with_is_marked_at_each_hit(flag: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """A walk may clear a mark (a script's walk starts without the `$(…)` its caller's shells end apart): a read kept
    from before marks it again, and only the marks it made itself."""
    monkeypatch.setitem(live_run._STATE, "text_reads", {})
    for each in live_run._ONCE_FLAGS:
        monkeypatch.setitem(live_run._STATE, each, False)

    def read(text: str) -> str:
        live_run._STATE[flag] = live_run._STATE[flag] or text == "odd"
        return text

    for text in ("odd", "odd", "plain"):
        live_run._STATE[flag] = False
        live_run._once(read, text)
        assert live_run._STATE[flag] is (text == "odd")
        assert not any(live_run._STATE[each] for each in live_run._ONCE_FLAGS if each != flag)
    live_run._STATE[flag] = True
    live_run._once(read, "plain")
    assert live_run._STATE[flag] is True  # what the command was marked before stays


def test_the_controls_are_refused_as_they_were(vault: Path) -> None:  # noqa: F811
    """With the word left out, each runner's command is one the gate already refused: what the shifted one becomes."""
    for runner in RUNNERS:
        _denied(_decision(vault, "Bash", {"command": runner.format("").replace("  ", " ") + SQL}))


def test_too_many_readings_are_refused(vault: Path) -> None:  # noqa: F811
    command = "env " + " ".join(f"-u $V{i}" for i in range(12)) + " ls docs"
    assert live_run.denied_word("too_many") in _denied(_decision(vault, "Bash", {"command": command}))


@pytest.mark.parametrize(
    "command",
    [
        "stdbuf -o $A$B$C$D$E$F$G ls docs",
        "stdbuf -o {$A,$B,$C,$D,$E,$F,$G,$H} ls docs",
        "Y='5 sqlite3'; nice -n $A$B$C$D$E$F$G$Y -init docs/a.sql",
    ],
)
def test_a_word_with_too_many_texts_is_refused(vault: Path, command: str) -> None:  # noqa: F811
    assert live_run.denied_word("too_many") in _denied(_decision(vault, "Bash", {"command": command}))


def test_a_command_with_too_many_readings_in_all_is_refused(vault: Path) -> None:  # noqa: F811
    """Each of them, and each a nested shell has, is judged in full: together they are held to what the hook has time
    for, and one more refuses the command."""
    one = "stdbuf -o $A ls docs"
    assert _decision(vault, "Bash", {"command": "; ".join([one] * 20)}) is None
    many = "; ".join([one] * (runner_words.MAX_IN_ALL + 1))
    assert live_run.denied_word("too_many") in _denied(_decision(vault, "Bash", {"command": many}))


def test_values_that_name_each_other_are_followed_once_each(monkeypatch: pytest.MonkeyPatch) -> None:
    """``A="$B$C"; B="$C$D"`` …: each name is looked up once, not once for each way to it."""
    text = "; ".join(f'X{i}="$X{i + 1}$X{i + 2}"' for i in range(40))
    looked: list[str] = []
    given = runner_words._given
    monkeypatch.setitem(live_run._STATE, "texts", [text])
    monkeypatch.setattr(runner_words, "_given", lambda texts, name: looked.append(name) or given(texts, name))
    assert not runner_words._spreads("${X0}")
    assert len(looked) == len(set(looked)) == 42


def test_a_value_that_names_itself_is_followed_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """``X="$X$Y"``, and a function that passes its own ``$1`` on: the look-up ends, as the hook's time does."""
    monkeypatch.setitem(live_run._STATE, "texts", ['X="$X$Y"; Y="$X"'])
    monkeypatch.setitem(live_run._STATE, "args", [(["$1"], True)])
    assert [runner_words._spreads(text) for text in ("${X#a}", "${1:-5}", "${@:1}", "$Y$1")] == [False] * 4


@pytest.mark.parametrize(
    ("word", "live"),
    [
        ("a`date`b", ["`date`"]),
        ("$(date)x", ["$(date)"]),
        ("$((1 + 2))$#$$$?${#x}", []),  # numbers: always one word
        ("$-$!", ["$-", "$!"]),
        ("a$.b$", []),
        ("$=x${~y}${z:-5}", ["$=x", "${~y}", "${z:-5}"]),
    ],
)
def test_a_words_expansions_are_found(word: str, live: list[str]) -> None:
    pieces = list(runner_words._pieces(word))
    assert "".join(piece.text for piece in pieces) == word
    assert [piece.text for piece in pieces if piece.live] == live


def test_words_without_their_shielded_twins_are_read_as_they_are(monkeypatch: pytest.MonkeyPatch) -> None:
    # What the command judged last set stays in _STATE, and its `X=…` would be read here as this `$X`'s value.
    empty: dict[str, object] = {"texts": [], "printed": [], "args": [], "words": {}, "sure": {}, "functions": {}}
    for each, value in empty.items():
        monkeypatch.setitem(live_run._STATE, each, value)
    assert runner_words.readings(["nice", "-n", "$X", "5", "ls"], []) == [(["nice", "-n", "5", "ls"],) * 2]
