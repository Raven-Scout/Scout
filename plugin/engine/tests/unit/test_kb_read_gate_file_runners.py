"""The KB read gate refuses, in a scheduled run, a search or a pager that hands the files it reads to another
program (scout.kb.file_runners): `rg --pre bash x docs` runs every file under docs/ as a shell script, and
`MANPAGER=bash man ./page` runs the rendered page. Same class as #840 (script files run by a shell): the gate never
reads those files. A plain decompressor or pager, an empty value and a search without one stay allowed, and a
`--pre ./script` is judged as that script's run.
"""

from __future__ import annotations

import io
import json
import re
from pathlib import Path

import pytest

from scout.hooks import kb_read_gate as gate
from scout.kb import live_run
from scout.kb.file_runners import RUNS_FILES, runs_files_form
from tests.unit.test_hook_prefilter_differential import World, _judged
from tests.unit.test_hook_prefilter_differential import world as world  # noqa: PLC0414 - the shell stage's fixture
from tests.unit.test_hooks_kb_read_gate import RUN, _denied


@pytest.fixture
def vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A synthetic vault: a KB note, a docs folder with a harmless stand-in script, a scheduled run's config."""
    v = tmp_path / "home" / "Vault"
    for rel in ("knowledge-base/people.md", "docs/a.md", "action-items/context/x.md"):
        (v / rel).parent.mkdir(parents=True, exist_ok=True)
        (v / rel).write_text("x\n")
    (v / "docs/stand-in.sh").write_text("touch ran-it\n")
    (v / "scout-config.yaml").write_text("user: {}\n")
    monkeypatch.setenv("SCOUT_DATA_DIR", str(v))
    return v.resolve()


def _run(vault: Path, command: str, env: dict[str, str] = RUN):
    body = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(vault), "session_id": "s1"}
    return gate.run(stdin=io.StringIO(json.dumps(body)), env={**env, "HOME": str(vault.parent)})


# Review round 21: the shell runs another word than the one the gate's readers take for the program, so the command
# fails closed: env sets any word with an `=` (zsh makes `=rg` rg's path first), and zsh globs a command's name too.
UNPLACED = [
    "env a.b=1 =rg --pre bash x docs",
    "env 1=2 =rg --pre bash x docs",
    "env é=1 =rg --pre bash x docs",
    "command env a.b=1 =rg --pre bash x docs",
    "env a.b=1 =man -P bash ./docs/a.md",
    "env a.b=1 =git -c core.pager=bash log",
    "env a.b=1 r?g --pre bash x docs",
    "env a.b=1 $R --pre bash x docs",
    'env a.b=1 "$(echo rg)" --pre bash x docs',
    "env a.b=1 {rg,--pre=bash} x docs",
    "env X=1 {rg,--pre=bash} x docs",
    "env -u X a.b=1 =rg --pre bash x docs",
    "env -- a.b=1 =rg --pre bash x docs",
    "env X=1 env a.b=1 =rg --pre bash x docs",
    "/usr/bin/env a.b=1 =rg --pre bash x docs",
    "genv a.b=1 =rg --pre bash x docs",
    "busybox env a.b=1 =rg --pre bash x docs",
    "=env a.b=1 =rg --pre bash x docs",
    "E=env; $E a.b=1 =rg --pre bash x docs",
    "env X=1 =env a.b=1 =rg --pre bash x docs",
    "nice env a.b=1 r?g --pre bash x docs",
    "find docs -exec env a.b=1 =rg --pre bash x {} \\;",
    "echo x | xargs env a.b=1 =rg --pre bash",
    "env -S 'a.b=1' rg --pre bash x docs",
    "env -Sa.b=1 rg --pre bash x docs",
    "env -vS 'a.b=1' =rg --pre bash x docs",
    "env --split-string='a.b=1' rg --pre bash x docs",
    "env -S '-S a.b=1' rg --pre bash x docs",
    "touch x=; env x=(:s/x=/rg/) --pre bash x docs",
    "env a.b=1 x=(:s/x=/rg/) --pre bash x docs",
    "touch rgx; rgx(:s/x//) --pre bash x docs",
    "touch rgx; command rgx(:s/x//) --pre bash x docs",
    "touch rgx; env rgx(:s/x//) --pre bash x docs",
    "touch rgx; nice rgx(:s/x//) --pre bash x docs",
    "touch rgx; xargs rgx(:s/x//) --pre bash x < docs/a.md",
    # round 22: a rewritten name hides behind the word it is filled in as (`=rg(:t)` is `rg:t`), and so does one
    # among a runner's options; find's -exec runs a runner's chain too
    "=rg(N) --pre bash x docs",
    "=rg(:t) --pre bash x docs",
    "=rg(:A) --pre bash x docs",
    "=rg(-.) --pre bash x docs",
    '"=rg"(N) --pre bash x docs',
    "env X=1 =rg(N) --pre bash x docs",
    "nice =rg(N) --pre bash x docs",
    "echo x | xargs =rg(N) --pre bash",
    "=env(N) a.b=1 rg --pre bash x docs",
    "=sh(N) -c 'rg --pre bash x docs'",
    "=git(N) -c core.pager=bash log",
    "=sqlite3(N) x.db < docs/a.md",
    "=man(N) -P bash ./docs/a.md",
    "X=/opt/homebrew/bin/rg; ${X}(N) --pre bash x docs",
    "touch rgx; X=rg; ${X}x(:s/x//) --pre bash x docs",
    "E=nice; $E =rg(N) --pre bash x docs",
    "E=env; $E X=1 =rg(N) --pre bash x docs",
    "X=rg; for i in 1; do ${X}(N) --pre bash x docs; done",
    "f() { =rg(N) --pre bash x docs; }; f",
    "eval '=rg(N) --pre bash x docs'",
    "if true; then =rg(N) --pre bash x docs; fi",
    "env -S 'nice -n' 5 =rg(N) --pre bash x docs",
    "nice gone(N) rg --pre bash x docs",
    "nice -n gone(N) 5 rg --pre bash x docs",
    "timeout gone(N) 5 rg --pre bash x docs",
    "env -u gone(N) Y rg --pre bash x docs",
    "find docs -name a.md -exec nice env a.b=1 rg --pre bash x docs \\;",
    "find docs -exec nice env -S 'a.b=1' rg --pre bash x docs \\;",
    "find docs -exec env env a.b=1 =rg --pre bash x docs \\;",
    "find docs -exec env X=1 env a.b=1 =rg --pre bash x docs \\;",
    "find docs -exec nohup env a.b=1 =rg --pre bash x docs \\;",
    "find docs -execdir nice env a.b=1 rg --pre bash x docs \\;",
    "find docs -ok nice env a.b=1 rg --pre bash x docs \\;",
    "find docs -okdir nice env a.b=1 rg --pre bash x docs \\;",
    "find docs -exec ls {} \\; -exec nice env a.b=1 rg --pre bash x docs \\;",
    "nice find docs -exec nice env a.b=1 rg --pre bash x docs \\;",
    "find docs -exec =rg(N) --pre bash x docs \\;",
    "find docs -exec nice =rg(N) --pre bash x docs \\;",
    "find docs -exec nice -n gone(N) 5 rg --pre bash x docs \\;",
    # zsh's `~r` is the path in `r`
    "r=/opt/homebrew/bin/rg; ~r --pre bash x docs",
    "r=/opt/homebrew/bin/rg; nice ~r --pre bash x docs",
    # round 23: a quoted `\\;` ends no clause; the shell builds find's or fd's action, or hides a program's code option
    "find docs -name a.md -exec env -u '\\;' env a.b=1 rg --pre bash x docs \\;",
    "find docs -ok(N) rg --pre bash x docs \\;",
    "find docs -exec(N) rg --pre bash x docs \\;",
    "find docs -exec(:s/z/z/) rg --pre bash x docs \\;",
    "find docs -exe(c|d) rg --pre bash x docs \\;",
    "touch x; find docs x(:s/x/-ok/) rg --pre bash x docs \\;",
    "find docs -name gone(N) -newer -exec rg --pre bash x docs \\;",
    "find docs -name a.md {-exec,rg} --pre bash x docs \\;",
    "touch ./-exec; find docs -exe? rg --pre bash x docs \\;",
    "touch ./-exec; find docs -e* rg --pre bash x docs \\;",
    "E=-exec; find docs -name a.md $E env env a.b=1 rg --pre bash x docs \\;",
    "find docs ${X:--exec} rg --pre bash x docs \\;",
    "find docs -exec sh gone(N) -c 'rg --pre bash x docs' \\;",
    "fd x docs -x(N) rg --pre bash x docs",
    "fd x docs {-x,rg} --pre bash x docs",
    "fd x docs {-xrg,--pre=bash} x docs",
    "sh gone(N) -c 'rg --pre bash x docs'",
    "bash -e gone(N) -c 'rg --pre bash x docs'",
    "touch x; sh x(:s/x/-c/) 'rg --pre bash x docs'",
    "sh {-c,'rg --pre bash x docs'}",
    "sh -e{c,x} 'rg --pre bash x docs'",
    "touch ./-c; sh -[c] 'rg --pre bash x docs'",
    "python3 gone(N) -c \"import os; os.system('rg --pre bash x docs')\"",
    "perl gone(N) -e 'system(\"rg --pre bash x docs\")'",
    "E=-e; perl $E 'system(\"rg --pre bash x docs\")'",
    "node gone(N) -e 'x'",
    "awk gone(N) 'BEGIN{system(\"rg --pre bash x docs\")}'",
    "sed gone(N) -n '1e rg --pre bash x docs' docs/a.md",
    "sed -n p x(:s/x/-e/) '1e rg --pre bash x docs' docs/a.md",
    "make gone(N) --eval='x:;rg --pre bash x docs'",
    # an option built before the program's own end, or after code that more may follow (`perl -e A -e B` runs both)
    "o=; python3 $o {-c,'print(1)'}",
    "for o in -c x; do python3 $o 'print(1)'; done",
    "o=-c; python3 -W ignore $o 'print(1)'",
    "s='-c x'; python3 $s",
    "s='x -c'; python3 -W $s 'print(1)'",
    "python3 -c gone(N) 'print(1)'",
    "bash -c -o {pipefail,'cat docs/a.md'}",
    "for f in -efoo b; do perl -e 'print 1' \"$f\"; done",
    "for f in -p b; do node -e '1' \"$f\" '2'; done",
    # review of #1080: a glob as the shell reads it, which fnmatch doesn't; EXTENDED_GLOB, NO_CASE_GLOB, `${~E}`
    "touch ./-exec; find docs -name a.md -exe[^d] rg --pre bash x docs \\;",
    "touch ./-exec; find docs -name a.md -exe[a-c] rg --pre bash x docs \\;",
    "touch ./-exec; find docs -name a.md -exe[[:alpha:]] rg --pre bash x docs \\;",
    "touch ./-exec; find docs -name a.md -[[:alpha:]]xec rg --pre bash x docs \\;",
    "touch ./-ok; find docs -name a.md -o[^z] rg --pre bash x docs \\;",
    "setopt extendedglob; find docs -name a.md -exe^d rg --pre bash x docs \\;",
    "setopt extendedglob; find docs -name a.md -exec# rg --pre bash x docs \\;",
    "setopt nocaseglob; find docs -name a.md -EXE? rg --pre bash x docs \\;",
    "E='-exe?'; find docs -name a.md ${~E} rg --pre bash x docs \\;",
    "touch ./-x; fd x docs -[^z] rg --pre bash x docs",
    # a glob that starts with no dash, and matches an option's file
    "touch ./-c; sh ?c 'rg --pre bash x docs'",
    "touch ./-c; sh [-]c 'rg --pre bash x docs'",
    "touch ./-c; sh *c 'rg --pre bash x docs'",
    "touch ./-c; sh [^z]c 'rg --pre bash x docs'",
    "touch ./-c; python3 ?c \"import os; os.system('rg --pre bash x docs')\"",
    "touch ./-e; perl ?e 'system(\"rg --pre bash x docs\")'",
    "touch ./-e; ruby ?e 'system(\"rg --pre bash x docs\")'",
    # a plain glob goes under NULL_GLOB, as `gone(N)` does anywhere
    "setopt nullglob; sh gone* -c 'rg --pre bash x docs'",
    "shopt -s nullglob; sh gone* -c 'rg --pre bash x docs'",
    "setopt NULL_GLOB; python3 gone* -c \"import os; os.system('rg --pre bash x docs')\"",
    "set -G; sh gone* -c 'rg --pre bash x docs'",
    "setopt nullglob; nice -n gone* 5 rg --pre bash x docs",
    "setopt nullglob; find docs -name gone* -name -exec rg --pre bash x docs \\;",
    "setopt nullglob extendedglob; sh gone^x -c 'rg --pre bash x docs'",
    "setopt nullglob extendedglob; sh gone# -c 'rg --pre bash x docs'",
    "setopt nullglob extendedglob; sh '^x'gone^x -c 'rg --pre bash x docs'",
    "bash *",  # a file named `-c`
    # a value the command sets splits into more words than the test's or `-j`'s
    "N='1 -exec rg --pre bash x docs ;'; find docs -mtime -$N",
    "N='4 --eval=x:;rg'; make -j$N",
    "X=; find docs -name $X -name -exec rg --pre bash x docs \\;",
    # a known value that isn't only plain options
    "O=-W; python3 $O ignore -c \"import os; os.system('rg --pre bash x docs')\"",
    "O='-u -c'; python3 $O \"import os; os.system('rg --pre bash x docs')\"",
    "O=-u; P=-c; python3 $O $P \"import os; os.system('rg --pre bash x docs')\"",
    "for o in -u -c; do python3 $o 'print(1)'; done",
    "find docs -mtime 1 -$X rg --pre bash x docs \\;",
    # review of #1080, round 2: a glob a value holds, code in the matched file's name, `zsh -G`
    "touch ./-c; for a in ?c; do python3 $a \"import os; os.system('rg --pre bash x docs')\"; done",
    "touch ./-c; python3 ${X:-?c} \"import os; os.system('rg --pre bash x docs')\"",
    "touch ./-c; E='?c'; python3 $E \"import os; os.system('rg --pre bash x docs')\"",
    "touch ./-c; E='?c'; python3 ${~E} \"import os; os.system('rg --pre bash x docs')\"",
    "setopt nullglob; E='gone*'; python3 $E -c \"import os; os.system('rg --pre bash x docs')\"",
    "shopt -s nullglob; E='gone*'; python3 $E -c \"import os; os.system('rg --pre bash x docs')\"",
    "touch './-esystem(\"rg --pre bash x docs\")'; perl ?e*\\) docs/a.md",
    "touch './-cimport os; os.system(\"rg --pre bash x docs\")'; python3 ?c*\\) docs/a.md",
    "touch './-esystem(\"rg --pre bash x docs\")'; ruby ?e*\\) docs/a.md",
    "zsh -G -c 'sh gone* -c \"rg --pre bash x docs\"'",
    "o=nullglob; setopt $o; sh gone* -c 'rg --pre bash x docs'",
    "setopt nullglob; sh gone* docs/a.md",
    "setopt nullglob; E=-exec; find docs -name gone* -name $E rg --pre bash x docs \\;",
    # a parameter's flags are read through: what `$E` may be, `${(q)E}` may be
    "E=-exec; find docs ${(q)E} rg --pre bash x docs \\;",
    "E=-EXEC; find docs ${(L)E} rg --pre bash x docs \\;",
    "E=-c; python3 ${(q)E} \"import os; os.system('rg --pre bash x docs')\"",
    "E=-C; python3 ${(L)E} \"import os; os.system('rg --pre bash x docs')\"",
    "E='-c x'; python3 ${(z)E} 'print(1)'",
    "E='?c'; python3 ${~${(q)E}} 'print(1)'",
    "c=x; python3 ${(l:2::-:)c} 'print(1)'",
    "E=x,-c; python3 ${(s:,:)E} 'print(1)'",
    "E=xe-c; python3 ${(s:e:)E} 'print(1)'",
    "E='\"-c\"'; python3 ${(Q)E} 'print(1)'",
    "setopt nullglob; find docs -exec sh gone* -c 'rg --pre bash x docs' \\;",
    "setopt nullglob; find docs -exec nice -n gone* 5 rg --pre bash x docs \\;",
    "make ${(z)X:---eval=x} all",
    "E=-c; timeout 5 python3 ${(q)E} 'print(1)'",
    "E=-c; xargs python3 ${(q)E} 'print(1)'",
    "E=-exec; timeout 5 find docs ${(q)E} rg --pre bash x docs \\;",
    "setopt nullglob; timeout 5 python3 gone* -c 'print(1)'",
    "p=x; qp=-c; python3 ${qp} 'print(1)'; echo ${(q)p}",
    # round 3: a glob that may go ends no options, so the next word may come where it was
    "setopt nullglob; touch './rg --pre bash x docs' ./-c; sh gone* ?c rg*",
    "shopt -s nullglob; touch './rg --pre bash x docs' ./-c; sh gone* ?c rg*",
    "setopt nullglob; touch './rg --pre bash x docs' ./-c; timeout 5 sh gone* ?c rg*",
    "setopt nullglob; touch './-cimport os; os.system(\"rg --pre bash x docs\")'; python3 gone* -c*",
    "shopt -s nullglob; touch './-esystem(\"rg --pre bash x docs\")'; perl gone* -e*",
    "setopt nullglob; touch './-esystem(\"rg --pre bash x docs\")'; ruby gone* ?e*\\)",
    "setopt nullglob; touch ./-c; python3 gone* docs/zz* ?c \"import os; os.system('rg --pre bash x docs')\"",
    # only a plain `${(flags)NAME}` is read through
    "O=-u; python3 ${(q)O/u/c} \"import os; os.system('rg --pre bash x docs')\"",
    "E=x/-c; python3 ${(q)E:t} \"import os; os.system('rg --pre bash x docs')\"",
    "E=x; python3 ${(q)E:s/x/-c/} \"import os; os.system('rg --pre bash x docs')\"",
    "python3 ${(q)E:--c} \"import os; os.system('rg --pre bash x docs')\"",
    "python3 -W ${(z)X:-x -c} \"import os; os.system('rg --pre bash x docs')\"",
    "find docs -name ${(z)X:-a.md -exec} rg --pre bash x docs \\;",
    "E=';-c'; python3 -W ${(z)E} \"import os; os.system('rg --pre bash x docs')\"",
    "E='x -c'; python3 -W ${(z)E} \"import os; os.system('rg --pre bash x docs')\"",
    "touch ./-c; python3 ${(q)~X:-?c} \"import os; os.system('rg --pre bash x docs')\"",
    "python3 ${(z)${ARGS}} a",
    # a quoted glob a value holds
    "shopt -s nullglob; for E in 'gone*'; do python3 $E -c \"import os; os.system('rg --pre bash x docs')\"; done",
    "shopt -s nullglob; for E in x gone\\*; do python3 $E -c \"import os; os.system('rg --pre bash x docs')\"; done",
    "shopt -s nullglob; : ${E:=gone*}; python3 $E -c \"import os; os.system('rg --pre bash x docs')\"",
    "E='gone(N)'; python3 ${~E} -c \"import os; os.system('rg --pre bash x docs')\"",
    # more ways to turn NULL_GLOB on
    "zsh --null-glob -c 'sh gone* -c \"rg --pre bash x docs\"'",
    "g=-G; zsh $g -c 'sh gone* -c \"rg --pre bash x docs\"'",
    "z=zsh; A=1 $z -G -c 'sh gone* -c \"rg --pre bash x docs\"'",
    "z=zsh; nice $z -G -c 'sh gone* -c \"rg --pre bash x docs\"'",
    "o=nullglob; z=zsh; nice $z -o $o -c 'sh gone* -c \"rg --pre bash x docs\"'",
    "a=null; o=${a}glob; z=zsh; if $z -o $o -c 'sh gone* -c \"rg --pre bash x docs\"'; then :; fi",
    # round 4: an unquoted variable may go, also next to a quoted one
    "setopt nullglob; E='gone*'; echo \"$E\"; python3 $E -c \"import os; os.system('rg --pre bash x docs')\"",
    "shopt -s nullglob; E='gone*'; timeout 5 python3 $E -c \"import os; os.system('rg --pre bash x docs')\"",
    "setopt nullglob; E='gone*'; python3 $~E -c \"import os; os.system('rg --pre bash x docs')\"",
    "setopt nullglob; E='gone*'; python3 ${~E} -c \"import os; os.system('rg --pre bash x docs')\"",
    "shopt -s nullglob; E='gone*'; python3 ${E%x} -c \"import os; os.system('rg --pre bash x docs')\"",
    "shopt -s nullglob; E='gone*'; python3 \"docs/$E\"* -c \"import os; os.system('rg --pre bash x docs')\"",
    'setopt nullglob; E=-c; python3 "$E" "import os; os.system(\'rg --pre bash x docs\')"',
    "setopt nullglob; E='gone*'; find docs -name \"$E\" -name $E -name -exec rg --pre bash x docs \\;",
    "touch ./-c; E='?c'; echo \"$E\"; timeout 5 python3 $E 'print(1)'",
    "touch ./-c; E='x'; python3 ?\"$E\" 'print(1)'",
    "E='-[ce]'; python3 \"$E\" 'print(1)'",
    "g=-G; set $g; sh gone* -c 'rg --pre bash x docs'",
    "g=-fG; h=$g; zsh $h -c 'sh gone* -c \"rg --pre bash x docs\"'",
]

MUST_DENY = [
    *UNPLACED,
    # review round 23: the terminators find, bfs and fd each read, and fd's action inside a word
    "find docs -name a.md -exec rg '\\;' --pre bash x docs \\;",
    'find docs -name a.md -exec rg "\\;" --pre bash x docs \\;',
    "find docs -name a.md -exec rg \\\\; --pre bash x docs \\;",
    "find docs -exec rg ';x' --pre bash x docs \\;",
    "fd x docs -x rg '\\;' --pre bash x docs",
    "fd x docs -x rg ';x' --pre bash x docs",
    "fd x docs -Hx rg --pre bash x docs",
    "fd x docs -xrg --pre bash x docs",
    "fd x docs --exec=rg --pre bash x docs",
    # review of #1080: plain options a variable holds are put in, and what follows them is read
    "O=-u; python3 $O -c \"import os; os.system('rg --pre bash x docs')\"",
    "O=-w; perl $O -e 'system(\"rg --pre bash x docs\")'",
    "O=-n; sed $O '1e rg --pre bash x docs' docs/a.md",
    # ripgrep's preprocessor: a shell, an interpreter, a runner, or a value the gate can't name
    "rg --pre bash x docs",
    "rg --pre=bash x docs",
    "rg --pre sh --pre-glob '*.sh' x docs",
    "rg --pre 'bash' x docs",
    "rg --pre python3 x docs",
    "rg --pre node x docs",
    "rg --pre env x docs",
    "rg --pre xargs x docs",
    "rg --pre pdftotext x docs",  # a bare name the gate doesn't know
    "rg --pre /usr/bin/bash x docs",
    "rg --pre /opt/homebrew/bin/python3 x docs",
    "rg --pre ./tools/bash x docs",  # a shell by name, wherever it lives
    "rg --pre '$X' x docs",
    'rg --pre "$X" x docs',
    "rg --pre 'cat x' x docs",
    "rg x docs --pre bash",
    "rg --pre",
    "rg --hostname-bin bash --hyperlink-format=default x docs",
    # the same, from a variable this command sets, in a loop, through xargs, find -exec or a nested shell
    "X=--pre=bash; rg $X x docs",
    "X=bash; rg --pre $X x docs",
    "for p in --pre=bash a; do rg $p docs; done",
    "xargs rg --pre bash x < docs/a.md",
    "find docs -exec rg --pre bash x {} +",
    "sh -c 'rg --pre=bash x docs'",
    "bash -c 'rg --pre bash x docs'",
    "eval 'rg --pre bash x docs'",
    "timeout 5 rg --pre bash x docs",
    # a ripgrep config file, which may hold --pre
    "RIPGREP_CONFIG_PATH=./c rg x docs",
    "export RIPGREP_CONFIG_PATH=./c; rg x docs",
    # ugrep (and the shell snapshot's grep, which is ugrep)
    "ugrep --filter='sh:bash' x docs",
    "ugrep --filter 'sh:bash' x docs",
    "ugrep --filt='sh:bash' x docs",
    "ugrep --pager=bash x docs",
    "ugrep --view x docs",
    "ugrep --config=./c x docs",
    "ugrep ---./c x docs",
    "grep --filter=sh:bash x docs/a.md",
    "egrep --filter=sh:bash x docs/a.md",
    "ug x docs",
    "ug+ x docs",
    # ag's and ack's pager, ack's config
    "ag --pager bash x docs",
    "ag --pager=bash x docs",
    "ack --pager=bash x docs",
    "ack --pager 'cat; bash' x docs",
    "ack --ackrc=./c x docs",
    "ACK_PAGER=bash ack x docs",
    "ACK_OPTIONS=--pager=bash ack x docs",
    # man's pager, browser and config file
    "MANPAGER=bash man ./docs/a.md",
    "PAGER=bash man ./docs/a.md",
    "MANPAGER='cat;bash' man ls",
    'MANPAGER="less | bash" man ls',
    "MANPAGER='less -o log' man ls",
    "MANPAGER=$X man ls",
    "MANPAGER=ca'b'sh man ls",
    "export MANPAGER=bash; man ./docs/a.md",
    "export MAN''PAGER=bash; man ls",
    "export $'MAN\\x50AGER'=bash; man ls",
    "read MANPAGER; man ls",
    "env MANPAGER=bash man ls",
    "MANOPT='-P bash' man ls",
    "man -P bash ./docs/a.md",
    "man -Pbash ./docs/a.md",
    "man -aP bash ls",
    "man -T -P bash ls",
    "man --pager=bash ./docs/a.md",
    "man --pager bash ./docs/a.md",
    "man --pag=bash ls",
    "man -H ls",
    "man --html=bash ls",
    "man -C ./c ls",
    "man --config-file=./c ls",
    # less's input preprocessor, for less, more and man
    "LESSOPEN='|bash %s' less docs/a.md",
    "LESSOPEN='|bash %s' more docs/a.md",
    "LESSOPEN='|-bash %s' man ls",
    "LESSCLOSE='bash %s' less docs/a.md",
    "LESSKEY=./k less docs/a.md",
    "LESS='+!bash' less docs/a.md",
    # a variable's words, in order (review of #1036, B1)
    "X='--pre bash'; rg $X cat docs",
    "for p in '--pre bash'; do rg $p cat docs; done",
    "X='-P bash'; man $X cat",
    # macOS's man is a shell script that evals its formatters on the page (B2)
    "TBL=/bin/sh NROFF=/bin/cat TROFF=/bin/cat EQN=/bin/cat PIC=/bin/cat REFER=/bin/cat MANPAGER=cat man ./docs/x.1",
    "export NROFF='/bin/sh -s --'; man ./docs/a.md",
    "TROFF=/bin/sh man -t ls",
    "MANROFFSEQ=t man -t ls",
    "VGRIND=/bin/sh man ls",
    "NROFF_ja=/bin/sh man ls",
    "export TBL_ja_JP=/bin/sh; man ls",
    # a lesskey file or text, whose #env may set LESSOPEN (B3)
    "less --lesskey-src=./docs/k docs/a.md",
    "less --lesskey-src ./docs/k docs/a.md",
    "less --lesskey-s=./docs/k docs/a.md",
    "less --lesskey-file=./docs/k docs/a.md",
    "less --lesskey-content='#env' docs/a.md",
    "less -k ./docs/k docs/a.md",
    "less -k./docs/k docs/a.md",
    "less -Rk ./docs/k docs/a.md",
    "more --lesskey-src=./docs/k docs/a.md",
    "X=XDG_CONFIG_HOME; less docs/a.md",  # named at all (setting it is refused earlier, as git's hook settings)
    # a sourced file may set any of those variables (B4)
    ". ./docs/envfile; man ls",
    "source ./docs/envfile; less docs/a.md",
    "source ./docs/envfile && rg x docs",
    "{ . ./docs/envfile; }; more docs/a.md",
    "builtin source ./docs/envfile; man ls",
    # round 2: any word from an expansion the walk can't follow, verified in /bin/zsh -f and /bin/bash (B1)
    "X=(--pre bash); rg $X x docs",  # zsh: both words; bash: the first
    "X=(--pre=bash); rg $X x docs",
    "X='--pre bash'; rg ${=X} x docs",  # zsh's split
    'set -- --pre bash; rg "$@" x docs',
    "set -- --pre bash; rg $* x docs",
    "set -- --pre=bash; rg $1 x docs",
    "rg $argv x docs",
    "IFS=:; X='--pre:bash'; rg $X x docs",  # bash splits on the new IFS
    "typeset -a X; X=(--pre bash); rg $X x docs",
    "declare -a X=(--pre bash); rg ${X[@]} x docs",
    "read -A X; rg $X x docs",
    "read -a X; rg $X x docs",
    "X=(-P bash); man $X ls",
    "X=(--lesskey-src=./k); less $X docs/a.md",
    # round 2: a `.` or `source` in command position before the call, however it is spelled (B4)
    "if . ./docs/envfile; then man ls; fi",
    "! . ./docs/envfile; man ls",
    "while . ./docs/envfile; do man ls; break; done",
    "until . ./docs/envfile; do man ls; done",
    "if true; then :; elif . ./docs/envfile; then man ls; fi",
    "X=1 . ./docs/envfile; man ls",
    "\\. ./docs/envfile; man ls",
    "'source' ./docs/envfile; man ls",
    '"." ./docs/envfile; man ls',
    "s\\ource ./docs/envfile; man ls",
    "S=.; $S ./docs/envfile; man ls",
    "S=source; $S ./docs/envfile; less docs/a.md",
    "source .venv/bin/activate && rg x docs",  # a virtualenv's activate may set RIPGREP_CONFIG_PATH too
    # less run as more reads MORE (B3)
    "MORE='--lesskey-src=./lk' more docs/a.md",
    "MORE='--lesskey-src=./lk' PAGER=more man ls",
    "LESS_IS_MORE=1 less docs/a.md",
    # round 3: a source after the call, in a command that may run the call again or later (R1)
    "for i in 1 2; do rg x docs; . ./docs/envfile; done",
    "while :; do less docs/a.md; . ./docs/envfile; break; done",
    "until false; do man ls; source ./docs/envfile; break; done",
    "trap 'rg x docs' EXIT; . ./docs/envfile",
    "f() { rg x docs; }; . ./docs/envfile; f",
    "for f in a b; do rg x docs; done; . ./docs/envfile",  # failing closed: any loop counts a later source
    # round 3: any word the walk can't fill in with plain words, wherever it is not an operand (B1a); each
    # verified in /bin/zsh -f and /bin/bash (printf standing in for rg) to give a --pre word in one of them
    "rg $(printf -- '--pre bash') x docs",
    "rg `printf -- '--pre=bash'` x docs",
    "rg \"$(printf -- '--pre=bash')\" x docs",
    "X=$(echo --pre=bash); rg $X x docs",
    "rg $(<docs/rgc) x docs",
    "rg ${HOME:+--pre=bash} x docs",
    "X=--pre=bash; rg ${X:0} x docs",
    "X=(--pre=bash); Y=$X; rg $Y x docs",
    "X=(--pre bash); Y=$X; rg $Y x docs",
    'read -r p < docs/l; rg "$p" x docs',
    'while read -r p; do rg "$p" x docs; done < docs/l',
    "X='--pre bash'; rg $=X x docs",  # zsh
    "X=PRE; rg --${X:l}=bash x docs",  # zsh
    "typeset -l X=--PRE=BASH; rg $X x docs",  # zsh, bash 4+
    "Y=(--pre=bash); rg ${X:-$Y} x docs",  # zsh
    "printf -v X -- --pre=bash; rg $X x docs",  # bash
    "Y=X; X=--pre=bash; rg ${!Y} x docs",  # bash
    'rg $"--pre=bash" x docs',  # bash
    "X=--pre-bash; rg ${X/-bash/ bash} x docs",  # bash
    'files=(a b); rg x "${files[@]}"',
    'man "$1"',
    'rg "$p" docs',  # an unknown word where an option may be: `rg -e "$p" docs` instead
    'read x; grep -c "$x" docs/a.md',
    "grep -l TODO $(ls docs)",  # a file named --filter=md:bash in docs is an option: `grep -l TODO -- $(ls docs)`
    "rg TODO $(git ls-files scripts)",
    "for f in $(git ls-files '*.py'); do grep -n x $f; done",
    "git ls-files scripts | xargs rg TODO",
    "typeset -l f; for f in --PRE=BASH; do rg $f x docs; done",
    # round 4 (replay): the twins of what stays allowed. A live backquote; a loop over a glob, a listing or a file
    # that may name `--pre=bash.md` or `x --pre=bash.md` (verified in /bin/zsh -f and /bin/bash with such files):
    # a command's output is split on blanks in both shells, and bash splits an unquoted `$f` from a glob too
    "rg `echo --pre=bash` docs",
    'rg "`echo --pre=bash`" docs',
    "for f in *.md; do rg x $f; done",
    "cd docs && for f in *.md; do grep -l x $f; done",
    "for f in [-a]*; do rg x $f; done",
    # the same name looped twice, once over a listing that may start with `-`
    "for f in $(git ls-files docs); do grep x $f; done; for f in $(ls); do grep x $f; done",
    "for f in $(ls docs); do grep x $f; done",
    "for f in $(cat docs/list); do grep x $f; done",
    "for f in $(find docs -printf '%f\\n'); do grep x $f; done",
    "for f in docs/*.md; do grep -l x $f; done",
    "cd docs && for f in ./*.md; do grep -l x $f; done",
    "for f in $(git ls-files docs); do grep x $f; done",
    'for f in $(find docs -name "*.md" | sort); do grep -n x "$f"; done',
    # #1036 review: a loop word with a modifier, or one bash splits: `for f in docs/*.md; do grep x $f` hands
    # grep `docs/x` and `--pre=bash.md` for a file named `docs/x --pre=bash.md` (verified in /bin/bash)
    "for f in docs/*.md; do grep -l x ${f}; done",
    'for f in docs/*.md; do read f; grep x "$f"; done',  # set by more than the loop
    "for f in docs/*.md; do grep x $f:t; done",
    'for f in docs/*.md; do grep x "$f:t"; done',
    "for f in docs/*.md; do grep x $f[6,-1]; done",
    "for f in docs/*.md; do grep x ${f#docs/} docs/a.md; done",
    "for f in docs/*; do less ${f##*/}; done",
    "X=a/--pre=bash; rg x $X:t docs",
    'for f in $(find docs;ls docs); do grep x "$f"; done',
    'for f in $(find docs | tail -c 9); do grep x "$f"; done',
    'for f in $(git ls-files docs && ls docs); do grep x "$f"; done',
    "rg '`x`' `echo --pre=bash` docs",  # the same word quoted once and live once
    # gxargs and busybox xargs feed it as xargs does
    "ls docs | gxargs grep x",
    "ls docs | busybox xargs grep x",
    "ls docs | /opt/homebrew/bin/gxargs rg x",
    # review round 6: a loop variable set again in the body (zsh `${f::=…}`, an option glued to the name)
    'for f in docs/*.md; do : ${f::=--pre=bash}; rg x "$f"; done',
    'for f in docs/*.md; do echo ${f::=--pre=bash}; rg x "$f"; done',
    'for f in docs/*.md; do : ${${f::=--pre=bash}}; grep x "$f"; done',
    'for f in docs/*.md; do : ${f:=--pre=bash}; man "$f"; done',
    'for f in docs/*.md; do : ${f::=--filter=sh:bash}; ugrep x "$f"; done',
    'for f in docs/*.md; do printf -vf %s --pre=bash; rg x "$f"; done',
    'for f in docs/*.md; do print -vf -- --pre=bash; rg x "$f"; done',
    'for f in docs/*.md; do (( f = 1 )); rg x "$f"; done',
    'for f in docs/*.md; do f=--pre=bash; rg x "$f"; done',
    # review round 6: a brace list or range, which the shell makes into several words
    "rg {--pre=bash,x} docs",
    'for f in {--pre=bash,docs/a}; do rg x "$f"; done',
    "for f in {--pre=bash,docs/a}; do rg x $f; done",
    "ugrep {--filter=sh:bash,x} docs",
    "man {-Pbash,ls}",
    "less {-k./k,docs/a.md}",
    "rg {,--pre=bash} docs",
    "rg -{P,x}bash docs",
    "rg {-1..3} docs",
    "rg {a,{--pre=bash,b}} docs",
    "grep -E {-e,x}{1,3} docs/a.md",
    "rg $X{a,b} docs",
    'for f in {-1..3}; do rg x "$f"; done',
    # review round 7: zsh's BRACE_CCL expands `{-}` to `-`, a character at a time
    "setopt braceccl; rg {-}-pre=bash x docs",
    "setopt braceccl; rg x docs {-}-pre=bash",
    'setopt braceccl; for f in {-}-pre=bash; do rg x "$f" docs; done',
    "options[braceccl]=on; rg {-}-pre=bash x docs",
    "emulate -R zsh -o braceccl -c 'rg {-}-pre=bash x docs'",
    "setopt BRACE_CCL; rg {-}-pre=bash x docs",
    "set -o braceccl; rg {-}-pre=bash x docs",
    "setopt braceccl; rg {a-}-pre=bash x docs",
    "setopt braceccl; rg {+-/}-pre=bash x docs",
    "setopt braceccl; man {-}Pbash",
    "setopt braceccl; ugrep {-}-filter=sh:bash x docs",
    # review round 7: a name zparseopts or a nameref sets
    "X=docs/a.md; set -- --pre bash; zparseopts -D -E -pre:=X; rg x $X docs",
    'X=docs/a.md; set -- --pre=bash; zparseopts -D -E -pre:-=X; rg x "$X" docs',
    'for f in docs/a.md; do set -- --pre=bash; zparseopts -D -E -pre:-=f; rg x "$f" docs; done',
    'X=docs/a.md; zparseopts -a X pre:; rg x "$X" docs',
    "X=docs/a.md; declare -n g=X; g=--pre=bash; rg x $X docs",
    'X=docs/a.md; typeset -n g=X; g=--pre=bash; rg x "$X" docs',
    'X=docs/a.md; local -n g=X; g=--pre=bash; rg x "$X" docs',
    'X=docs/a.md; typeset -gn g=X; g=--pre=bash; rg x "$X" docs',
    # review round 6: Homebrew's g-named prefixes and a multi-call binary run what follows
    "cat docs/l | genv xargs rg x",
    "gnice xargs rg x < docs/l",
    "gtimeout 5 xargs rg x < docs/l",
    "gstdbuf -oL xargs rg x < docs/l",
    "genv -u X xargs rg x < docs/l",
    "ls docs | toybox xargs rg x",
    'busybox sh -c "rg --pre bash x docs"',
    'gnice sh -c "rg --pre bash x docs"',
    # xargs splits its input on blanks: even NUL-ended names aren't known to start with a folder
    "find notes -name '*.md' -print0 | xargs -0 grep -l TODO",
    "git ls-files -z docs | xargs -0 rg x",
    "find docs -print0 | xargs -0 -I{} rg x {}",
    "find docs -name '*.md' | xargs rg x",
    "find docs -name '*.md' -print0 | xargs rg x",
    "find docs -print0 | xargs -n10 rg x",
    "find docs -printf '%p\\0' | xargs -0 rg x",
    "git ls-files docs | xargs -0 rg x",
    "cat docs/list | xargs -0 rg x",
    "find docs -print0 | xargs -0 -a docs/list rg x",
    "find docs -name '*.md' -print0 | sort -z | xargs -0 rg -l x",
    # 17 x 17 values, more than are checked, one of them --pre=bash
    "for a in --pre=bash 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16; do "
    "for b in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17; do rg $a $b docs; done; done",
    # round 3: --no-config counts only as an option (B4b)
    "RIPGREP_CONFIG_PATH=./docs/rgc rg x docs -- --no-config",
    "RIPGREP_CONFIG_PATH=./docs/rgc rg -e --no-config docs",
    "export RIPGREP_CONFIG_PATH=./docs/rgc; rg -e --no-config docs",
    # round 3: words xargs or parallel add may be options (B1b)
    "cat docs/rgc | xargs rg x",
    "xargs -I{} rg {} x docs < docs/l",
    "find docs -name '*.md' | xargs rg x",
    "ls docs | parallel rg x",
    "find docs -name '*.md' | xargs -I{} rg x -- {}",
    # review round 8: a word from a variable is refused whatever the command set it to; the message says to
    # pass `--` before the files (`rg x -- "$X"`)
    "X='-n -i'; rg $X x docs",
    "X='-n -i'; for f in a b; do rg $X x docs; done",
    'OLDIFS=$IFS; IFS=,; X=docs; IFS=$OLDIFS; rg x "$X"',
    "for f in docs/a.md --pre=bash; do rg x $f; done",
    "rg x {-}",
    'X=docs/a.md; declare -r X; rg x "$X"',
    # review round 9: a variable is trusted only when each assignment is `NAME=literal` on its own at the top of the
    # command, nothing else can set it and nothing in the command is dynamic
    'cd docs && X=a.md; rg x "$X"',
    "X=docs; bash -c 'rg x \"$X\"'",
    'if true; then X=docs; fi; rg x "$X"',
    'for i in 1; do X=docs; done; rg x "$X"',
    '(X=docs); rg x "$X"',
    'X=docs | true; rg x "$X"',
    'true || X=docs; rg x "$X"',
    'rg x "$X"; X=docs',
    'X=docs; f() { X=-x; }; f; rg x "$X"',
    'X=docs; echo $(X=-x); rg x "$X"',
    'X=docs; case a in a) X=-x;; esac; rg x "$X"',
    'X=docs; (( X = -1 )); rg x "$X"',
    'X=docs; (( "X"=-1 )); rg x "$X"',
    'X=docs; (( X-- )); rg x "$X"',
    'X=docs; (( --X )); rg x "$X"',
    'X=docs; let X++; rg x "$X"',
    'X=docs; let "X"=1; rg x "$X"',
    'X=docs; : ${X:=-x}; rg x "$X"',
    'X=docs; X+=1; rg x "$X"',
    'X=docs; X[0]=-x; rg x "$X"',
    'X=docs; read X; rg x "$X"',
    "X=docs; zpar''seopts -D -E -pre:=X; rg x \"$X\"",
    'X=docs; z=read; $z X; rg x "$X"',
    'X=docs; declare -n R=X; R=--pre=bash; rg x "$X"',
    'X=docs; printf -v X %s -x; rg x "$X"',
    'X=docs; for X in -x; do :; done; rg x "$X"',
    'X=docs; eval "X=-x"; rg x "$X"',
    'X=docs; source ./e; rg x "$X"',
    "X=docs; alias rg='rg --pre=bash'; rg x \"$X\"",
    'X=docs X=-x; rg x "$X"',
    'X=-x; X=docs; rg x "$X"',
    "X='a -x'; rg x $X",
    "X=docs; IFS=o; rg x $X",
    'OPTARG=docs; rg x "$OPTARG"',
    'X=docs; rg x "$X:s/d/-/"',
    'X=docs; rg x "$X[1]"',
    "X=docs; rg x $X{-a,b}",
    # review round 10: a glob after a known value option's `=` stays that option; not after another option, not a
    # name that is itself an expansion, not an unquoted `$` (it may split), not a separate word
    "rg --glob=$X x docs",
    "rg --$o=*.md x docs",
    "rg --pre=*.sh x docs",
    "rg --glob *.md x docs",
    # IFS set for more than one command may split a trusted value
    "IFS=,; f=docs/a.md; grep x $f",
    "IFS=, export X; f=docs/a.md; grep x $f",
    "x=$(IFS=,; echo); f=docs/a.md; grep x $f",
    "case a in a) IFS=,;; esac; f=docs/a.md; grep x $f",
    'grep x "$f" <(echo); f=docs/a.md',
    # review round 11: a glob group in a search's own command, wherever that command sits
    "echo $(rg x !(a) docs)",
    "(rg x !(a) docs)",
    "if true; then rg x !(a) docs; fi",
    "rg x \\\n !(a) docs",
    "diff <(rg x !(a) docs) a",
    "sudo rg x !(a) docs",
    # review round 12: a zsh glob qualifier adds or rewrites words; any unquoted `(` is refused
    "rg x docs/a.md(P:--pre=bash:) docs",
    "rg x docs/a.md(:t:s/a.md/--pre=bash/) docs",
    "rg x ./docs/a.md(:t:s/a.md/--pre=bash/) docs",
    "rg x docs/*.md(:t:s/a.md/--pre=bash/) docs",
    "rg x docs/a.md(N:t:s/a.md/--pre=bash/) -- docs",
    "rg x ~/docs(P:--pre=bash:) docs",
    'for f in docs/*.md(P:--pre=bash:); do rg x "$f" docs; done',
    "rg -e x(P:--pre=bash:) docs",
    "rg x docs/*(.)",  # even a harmless qualifier: runs don't write them
    # zsh syntax the literal scan doesn't split refuses all trust
    'X=docs; repeat 1 do read X < docs/a.md; done; rg x "$X" docs',
    'X=docs; repeat 1 do . docs/envfile; done; rg --no-config x "$X" docs',
    'X=docs; if [[ -n 1 ]] { read X < docs/a.md }; rg x "$X" docs',
    'X=docs; { read X < docs/a.md } always { true }; rg x "$X" docs',
    'X=docs; while false { read X }; rg x "$X" docs',
    'X=docs; foreach y (a) read X; end; rg x "$X" docs',
    # a name the shell manages is never trusted
    "BASH_COMMAND=docs; rg -e 'a --pre=bash b' $BASH_COMMAND docs",
    'RANDOM=docs; rg x "$RANDOM"',
    'PATH=docs; path=--pre=bash; rg x "$PATH"',
    # review round 13: the program at any word of its command, a redirection's fd never a command's name, and a
    # name tied by case
    ">/dev/null rg x docs/a.md(P:--pre=bash:) docs",
    "2>/dev/null rg x docs/a.md(P:--pre=bash:) docs",
    "&>/dev/null rg x docs/a.md(P:--pre=bash:) docs",
    "<docs/a.md rg x docs/a.md(P:--pre=bash:) docs",
    "<<<x rg x docs/a.md(P:--pre=bash:) docs",
    "<<E rg x docs/a.md(P:--pre=bash:) docs\nE",
    "case a in a) rg x docs/a.md(P:--pre=bash:) docs;; esac",
    "case a in (a) rg x docs/a.md(P:--pre=bash:) docs;; esac",
    "case a { a) rg x docs/a.md(P:--pre=bash:) docs;; }",
    "f() rg x docs/a.md(P:--pre=bash:) docs; f",
    'X=docs/a.md; 2>/dev/null read X <<< --pre=bash; rg x "$X" docs',
    'X=docs/a.md; 0<<<--pre=bash read X; rg x "$X" docs',
    'X=docs/a.md; 2>&1 read X <<< --pre=bash; rg x "$X" docs',
    'X=docs/a.md; >|/dev/null read X <<< --pre=bash; rg x "$X" docs',
    'X=docs/a.md; {fd}>/dev/null read X <<< --pre=bash; rg x "$X" docs',
    'X=docs/a.md; 3<>/dev/null read X <<< --pre=bash; rg x "$X" docs',
    'WATCH=docs/a.md; watch=(--pre=bash); rg x "$WATCH" docs',
    'X=docs/a.md; typeset -T X x; x=(--pre=bash); rg x "$X" docs',
    'X=docs/a.md; x=--pre=bash; rg x "$X" docs',
    'X=docs/a.md; (( x = 1 )); rg x "$X" docs',
    'X=docs/a.md; : ${x:=1}; rg x "$X" docs',
    'X=docs/a.md; x++; rg x "$X" docs',
    # review round 14: the walk marks a word whose glob group or qualifier it rewrote, so neither a quoted or
    # escaped program name nor an `&` or `|` in a redirection hides one
    "'rg' x docs/a.md(P:--pre=bash:) docs",
    '"rg" x docs/a.md(P:--pre=bash:) docs',
    "r''g x docs/a.md(P:--pre=bash:) docs",
    '"r"g x docs/a.md(P:--pre=bash:) docs',
    "\\rg x docs/a.md(P:--pre=bash:) docs",
    "r\\g x docs/a.md(P:--pre=bash:) docs",
    "=rg x docs/a.md(P:--pre=bash:) docs",
    "rg x 2>&1 docs/a.md(P:--pre=bash:) docs",
    "rg x >&2 docs/a.md(P:--pre=bash:) docs",
    "rg x <&0 docs/a.md(P:--pre=bash:) docs",
    "rg x >&- docs/a.md(P:--pre=bash:) docs",
    "rg x 2>&- docs/a.md(P:--pre=bash:) docs",
    "rg x &>/dev/null docs/a.md(P:--pre=bash:) docs",
    "rg x &>>x docs/a.md(P:--pre=bash:) docs",
    "rg x >|x docs/a.md(P:--pre=bash:) docs",
    "rg x >>|x docs/a.md(P:--pre=bash:) docs",
    "rg x 2>|x docs/a.md(P:--pre=bash:) docs",
    'rg x "docs"/a.md(P:--pre=bash:) docs',
    'D=docs; rg x "$D"/a.md(P:--pre=bash:) docs',
    "rg x docs/{a,b}.md(P:--pre=bash:) docs",
    "for f in docs/a.md(P:--pre=bash:); do rg x $f docs; done",
    'for f (docs/a.md(P:--pre=bash:)) rg x "$f" docs',
    # review round 16: a mid-word `=(` and a closing backquote's `(` are qualifiers, never substitutions
    "rg x a[1]=(P:--pre=bash:) docs",
    "setopt extendedglob; rg x docs/a.md~x=(P:--pre=bash:)",
    "setopt extended_glob; rg x docs/a.md~x=(P:--pre=bash:)",
    "set -o extendedglob; rg x docs/a.md~x=(P:--pre=bash:)",
    "setopt extendedglob; rg x docs/a.md~=(P:--pre=bash:)",
    "setopt extendedglob; rg x docs/a.md~x=(P:--pre=bash:) docs",
    "zsh -fc 'setopt extendedglob; rg x docs/a.md~x=(P:--pre=bash:)'",
    "rg x `echo docs/a.md`(P:--pre=bash:) docs",
    "rg x a=(P:--pre=bash:) docs",
    # review round 15: a group the rewrite reads as a subshell (after a reserved word or an escaped separator in
    # argument position) hides no qualifier glued after it
    "rg x then (docs/a.md)(P:--pre=bash:)",
    "rg x do (docs/a.md)(P:--pre=bash:)",
    "rg x in (docs/a.md)(P:--pre=bash:)",
    "rg x if (docs/a.md)(P:--pre=bash:)",
    "rg x \\| (docs/a.md)(P:--pre=bash:)",
    "rg x \\; (docs/a.md)(P:--pre=bash:)",
    "rg x \\& (docs/a.md)(P:--pre=bash:)",
    "rg x \\) (docs/a.md)(P:--pre=bash:)",
    "rg x \\{ (docs/a.md)(P:--pre=bash:)",
    "rg x '' (docs/a.md)(P:--pre=bash:)",
    "rg x (docs/a.md)(P:--pre=bash:)",
    "rg x $(echo x) (docs/a.md)(P:--pre=bash:)",
    'for f in docs/a.md; do rg x "$f"(P:--pre=bash:); done',
    "for f in docs/a.md; do rg x $f(P:--pre=bash:); done",
    "for f in docs/a.md; do rg x ${f}(P:--pre=bash:); done",
    'for f in docs; do rg x "$f"/a.md(P:--pre=bash:); done',
    'for f (docs/a.md) rg x "$f"(P:--pre=bash:)',
    "rg x docs/a.md\\\n(P:--pre=bash:)",
    "rg x then docs/a.md(P:--pre=bash:)",
    "rg x then (docs/a.md|)(P:--pre=bash:)",
    "rg x then (docs/a.md)",
    "rg x then (docs)(P:--pre=bash:)",
    "rg x do (docs)(P:--pre=bash:)",
    "rg x in (docs)(P:--pre=bash:)",
    "rg x if (docs)(P:--pre=bash:)",
    "rg x \\| (docs)(P:--pre=bash:)",
    "rg x \\; (docs)(P:--pre=bash:)",
    "rg x \\& (docs)(P:--pre=bash:)",
    "rg x \\) (docs)(P:--pre=bash:)",
    "rg x \\{ (docs)(P:--pre=bash:)",
    "rg x '' (docs)(P:--pre=bash:)",
    "rg x (docs)(P:--pre=bash:)",
    "rg x $(echo x) (docs)(P:--pre=bash:)",
    'for f (docs) rg x "$f"(P:--pre=bash:)',
    "rg x then (docs|)(P:--pre=bash:)",
    "rg x then (docs)",
    "rg x ! (docs)(P:--pre=bash:)",
    "rg x time (docs)(P:--pre=bash:)",
    "rg x else (docs)(P:--pre=bash:)",
    "rg x \\` (docs)(P:--pre=bash:)",
    "rg x \\( (docs)(P:--pre=bash:)",
    "eval 'rg x docs/a.md(P:--pre=bash:)'",
    "zsh -c 'rg x docs/a.md(P:--pre=bash:)'",
    "zsh -fc 'rg x then (docs)(P:--pre=bash:)'",
    "eval 'rg x then (docs)(P:--pre=bash:)'",
    "f() { rg x then (docs)(P:--pre=bash:) }; f",
    "echo $(rg x then (docs)(P:--pre=bash:))",
    "cat <(rg x then (docs)(P:--pre=bash:))",
    "true && rg x then (docs)(P:--pre=bash:)",
    "less then (docs)(P:-Pbash:)",
    "rg x \\| docs(P:--pre=bash:)",
    "rg x \\; docs/a.md(P:--pre=bash:)",
    'for f in docs(P:--pre=bash:); do rg x "$f"; done',
    'for f in then (docs)(P:--pre=bash:); do rg x "$f"; done',
    'for f in \\| (docs)(P:--pre=bash:); do rg x "$f"; done',
    'for f in a\\; (docs)(P:--pre=bash:); do rg x "$f"; done',
    'for f (\\| (docs)(P:--pre=bash:)) rg x "$f"',
    'for f in do"cs"(P:--pre=bash:); do rg x "$f"; done',
    'for f in {docs,x}(P:--pre=bash:); do rg x "$f"; done',
    'for f in ~/../docs(P:--pre=bash:); do rg x "$f"; done',
    'for f (docs)(P:--pre=bash:) rg x "$f"',
    "rg x $(echo x)(P:--pre=bash:) docs",
    "for f in docs/*.md; do rg x $f; done",
    "for f in docs/a.md docs/b.md; do IFS=/; rg x $f; done",
    # review round 8: braceccl spelled without the word, now moot: every unquoted brace counts
    "setopt brace$(echo ccl); rg {-}-pre=bash x docs",
    "x=ccl; setopt brace$x; rg {-}-pre=bash x docs",
    "setopt -m 'brace*'; rg {-}-pre=bash x docs",
    "setopt -m '[b]raceccl'; rg {-}-pre=bash x docs",
    "setopt $'\\x62raceccl'; rg {-}-pre=bash x docs",
    "setopt brace{c,c}cl; rg {-}-pre=bash x docs",
    "setopt ${:-brace}ccl; rg {-}-pre=bash x docs",
    "X=(b r a c e c c l); setopt ${(j::)X}; rg {-}-pre=bash x docs",
    "x=ccl; options+=(brace$x on); rg {-}-pre=bash x docs",
    "emulate zsh -o $'\\x62raceccl' -c 'rg {-}-pre=bash x docs'",
    "emulate zsh -o brace$(echo ccl) -c 'rg {-}-pre=bash x docs'",
    # review round 8: a setter spelled apart, and names commands set on their own
    "X=docs/a.md; set -- --pre bash; zpar''seopts -D -E -pre:=X; rg x $X docs",
    'X=docs/a.md; z=zparseopts; set -- --pre bash; $z -D -E -pre:=X; rg x "$X" docs',
    'set -- -p --pre=bash; getopts p: o; rg x "$OPTARG" docs',
    'echo --pre=bash | read; rg x "$REPLY" docs',
    'select x in a; do rg x "$REPLY" docs; break; done',
    '[[ --pre=bash =~ .* ]]; rg x "$MATCH" docs',
    '[[ --pre=bash =~ (.*) ]]; rg x "${BASH_REMATCH[1]}" docs',
    # review round 8: a tilde word, an expansion that splits even quoted, and globs that may start with `-`
    "OLDPWD=--pre=bash; rg ~- x docs",
    "PWD=--pre=bash; rg ~+ x docs",
    "hash -d p=--pre=bash; rg ~p x docs",
    "rg ~[x] x docs",
    "echo ${HOME:s/a/b/}; rg x ~/docs",  # HOME named but to read it: `~/` is then anything
    'rg x "$HOME[1]"/docs',  # zsh's subscript: a character of it
    'rg x "$@"',
    'rg x "${a[@]}"',
    'rg x "$a[@]"',
    'rg x "${(f)X}"',
    'rg x "${=X}"',
    "rg x $'\\x2d-pre=bash' docs",
    'rg x "$(echo --pre=bash)" docs',
    "rg x `echo --pre=bash` docs",
    "rg x *.md",
    "rg x [-a]*",
    "rg x a#--pre=bash.md",
    "rg x ^a.md",
    "rg x !(a)--pre=bash.md",
    "rg x +(-)-pre=bash.md",
    "rg x @(|-)-pre=bash.md",
    "rg x (a|-)-pre=bash.md",
    "rg -e $P docs",
    "rg --regexp=$P docs",
    "rg -e$P docs",
    "rg x docs/$X",
    "rg -g *.md x docs",
    # review round 18: a ksh group with no `|` is still zsh qualifiers (even under KSH_GLOB, whatever `setopt` says
    # on the line), and a qualifier's `[…]` subscript is arithmetic that may run a command
    "setopt kshglob; echo docs/a.m?(e:touch RAN:)",
    "setopt kshglob\necho docs/a.m?(e:touch RAN:)",
    "setopt extendedglob; echo docs/a.m?(e:touch RAN:)",
    "echo docs/a.m?(e:touch RAN:); setopt kshglob",
    "setopt kshglob; unsetopt kshglob; echo docs/a.m?(oe:touch RAN:)",
    "setopt kshglob; unsetopt kshglob; echo docs/a.m?(+f)",
    "setopt kshglob; touch docs/a.md+; echo docs/a.md+(e:touch RAN:)",
    "setopt kshglob; echo docs/a.md@(e:touch RAN:)",
    "setopt kshglob; echo docs/a.md!(e:touch RAN:)",
    "setopt kshglob; zsh -fc 'echo docs/a.m?(e:touch RAN:)'",
    "zsh --kshglob -c 'echo docs/a.m?(e:touch RAN:)'",
    "setopt kshglob; rg x docs/a.m?(P:--pre=bash:)",
    "setopt kshglob; ls docs/@(readme).md",
    "setopt kshglob; ls docs/+(e).md",
    "a=(x y); v='a[$(touch RAN)]'; echo docs/a.md([v])",
    "ls docs/a.md([1,v])",
    "ls docs/a.md(om[v])",
    "ls docs/a.md(.[v])",
    "ls docs/*(Om[1,v])",
    "v='a[$(rg --pre=bash x docs)]'; rg x docs/a.md([v])",
    # review round 19: a subscript's digits are ASCII (zsh may read `٣` or `１` as a name), an array's name is ASCII
    # (zsh's C locale reads `aé=(…)` as a pattern), and `(#q…)` is qualifiers even with a `|` in it
    "a=(x y); ٣='a[$(touch RAN)]'; echo docs/a.md([٣])",
    "a=(x y); １='a[$(touch RAN)]'; echo docs/a.md([１])",
    "echo docs/a.md([1,١٢])",
    "ls docs/*(om[٣])",
    "touch 'aé='; aé=(e:touch RAN:)",
    "aé=(+f)",
    "x=1 aé=(e:touch RAN:)",
    "touch 'aé='; typeset aé=(e:touch RAN:)",
    "setopt extendedglob; ls docs/a.md(#qe:cmd|true:)",
    "setopt extendedglob; rg x docs/a.md(#qe:'rg --pre=bash x docs'|true:)",
    # review round 20: a non-ASCII name before `=` where a command's name goes is an assignment under UTF-8 (zsh;
    # bash 3.2 for Latin-1 letters) and the program name in the C locale: which word runs depends on the locale
    "aé=(x) rg --pre bash x docs",
    "aé=(x) MANPAGER=bash man ./docs/a.md",
    "é=1 rg --pre bash x docs",
    "ê=1 rg --pre bash x docs",
    "é=(x) rg --pre bash x docs",
    "é+=1 rg --pre bash x docs",
    "x=1 é=1 rg --pre bash x docs",
    "é=1 command rg --pre bash x docs",
    "command é=1 rg --pre bash x docs",
    "exec é=1 rg --pre bash x docs",
    "noglob é=1 rg --pre bash x docs",
    "- é=1 rg --pre bash x docs",
    "é=1 MANPAGER=bash man ./docs/a.md",
    "MANPAGER=bash é=1 man ./docs/a.md",
    "é=1 sqlite3 x.db < docs/a.md",
    "é=1 git -c core.pager=bash log",
    "é=1 xargs rg x < docs/a.md",
    "é=1 bash docs/stand-in.sh",
    # and env sets any word with an `=` before its program, not only a shell name's
    "env é=1 rg --pre bash x docs",
    "env a.b=1 rg --pre bash x docs",
    "env 'x y=1' rg --pre bash x docs",
    "env 1=2 rg --pre bash x docs",
    "env a.b=1 MANPAGER=bash man ./docs/a.md",
]


@pytest.mark.parametrize("command", MUST_DENY)
def test_a_program_that_hands_files_to_a_program_is_denied(vault: Path, command: str) -> None:
    reason = _denied(_run(vault, command))
    joined = live_run._joined_lines(command)  # a continued line glues the group to its word
    if any(live_run._qualifier_runs_code(m[1]) for m in _GLUED_GROUP.finditer(joined)):
        return  # review round 17: a qualifier with an `e` or `+` in it (`(P:--pre=bash:)`) fails closed first
    if live_run._foreign_assignment(command.split()):
        return  # review round 20: which word is the program depends on the locale, so it fails closed first
    if command in UNPLACED:
        return  # review round 21
    assert RUNS_FILES in reason and "runs each file as a script" in reason


@pytest.mark.parametrize("gap", ["", "\\\n"])
def test_a_glued_qualifier_is_denied_for_the_words_it_adds_too(vault: Path, monkeypatch, gap: str) -> None:
    """On one line or continued, zsh reads one word (`docs/a.md(P:--pre=bash:)`). The rule for a qualifier that may
    run code refuses it first; without that rule it is still refused, for the option it hands rg."""
    command = f"rg x docs/a.md{gap}(P:--pre=bash:)"
    assert _denied(_run(vault, command))
    monkeypatch.setattr(live_run, "_qualifier_runs_code", lambda inner: False)
    assert RUNS_FILES in _denied(_run(vault, command))


# A group glued to a word (a zsh glob qualifier where it has no `|`).
_GLUED_GROUP = re.compile(r"(?<=[^\s;&|(<>])\(([^()]*)\)")


@pytest.mark.parametrize(
    "command",
    [
        "rg x } (docs/a.md)(P:--pre=bash:)",
        "rg x } (docs)(P:--pre=bash:)",
        "for f (docs)(P:--pre=bash:) rg x docs",
        # review round 17: sort keys and any delimiter, and NAME=( after builtin, command or private, or a brace
        "setopt kshglob; echo docs/*(e:touch:)",
        "setopt kshglob; echo docs/*(a)(e:touch:)",
        "echo docs/@(e:touch:)",
        "echo docs/a.md(oe:touch RAN:)",
        "echo docs/a.md(Oe:touch RAN:)",
        "echo docs/a.md(n.oe:touch RAN:)",
        "echo docs/a.md(oe:touch RAN:N)",
        "f(){touch RAN}; echo docs/a.md(o+f)",
        "f(){touch RAN}; echo docs/a.md(O+f)",
        "echo docs/a.md(oe:rg --pre bash x docs:)",
        "echo docs/a.md(eXtouch RANX)",
        "echo docs/a.md(eatouch RANa)",
        "echo docs/a.md(e9touch RAN9)",
        "echo docs/a.md(oe:touch:)",
        "echo docs/a.md(eXtouchX)",
        "touch a=; builtin typeset a=(e:touch RAN:)",
        "touch a=; builtin local a=(e:touch RAN:)",
        "touch a=; builtin export a=(e:touch RAN:)",
        "touch a=; builtin declare a=(e:touch RAN:)",
        "touch a=; command typeset a=(e:touch RAN:)",
        "touch a=; private a=(e:touch RAN:)",
        "touch a=; builtin typeset a+=(e:touch RAN:)",
        "touch a=; if true; then builtin typeset a=(e:touch RAN:); fi",
        "touch a=; { builtin local a=(e:touch RAN:) }",
        "touch a=; (command typeset a=(e:touch RAN:))",
        "touch a=; time builtin typeset a=(e:touch RAN:)",
        "touch a=; ! builtin typeset a=(e:touch RAN:)",
        "touch a=; repeat 1 builtin typeset a=(e:touch RAN:)",
        "touch a=; for i in 1; do builtin typeset a=(e:touch RAN:); done",
        "touch a=; true && builtin typeset a=(e:touch RAN:)",
        "touch a=; echo | builtin typeset a=(e:touch RAN:)",
        "touch a=; f() { builtin typeset a=(e:touch RAN:) }; f",
        "touch '}a='; echo }a=(e:touch RAN:)",
        "touch 'x{a='; echo x{a=(e:touch RAN:)",
        "echo {a=(e:touch RAN:),b}",
        "a=(x(e:touch:))",
        "a=(docs/a.md(+f))",
        "touch a=; builtin typeset a=(eXtouchX)",
        "touch a=; private a=(+f)",
        # review round 16: a qualifier that runs code (quoted or not), or one the walk can't place
        "echo a=(+f)",
        "echo a[1]=(e:touch:)",
        "f() { reply=(--pre=bash) }; rg x docs/a.md(+f) docs",
        "rg x then (docs)(+f)",
        "setopt extendedglob; rg x docs/a.md~x=(#qP:--pre=bash:)",
        "setopt extendedglob; echo docs/a.md~x=(e:'touch RAN':)",
        "setopt extendedglob; echo docs/a.md~x=(e:touch:)",
        "echo `echo docs/a.md`(e:'touch RAN':)",
        "echo `echo docs/a.md`(e:'rg --pre=bash x docs':)",
        "zsh -fc \"echo \\`echo docs/a.md\\`(e:'touch RAN':)\"",
        "echo `echo docs/a.md`(+f)",
        "echo `echo docs/a.md`(e:touch:)",
        "echo docs/a.md(e:touch:)",
        "echo docs/*(+f)",
        "echo docs/a.md(e.touch.)",
        "ls docs/*(e:touch:)",
        "echo docs/(a|b)(e:touch:)",
        "echo docs/a.md(e:{cat,knowledge-base/people.md}:)",
    ],
)
def test_a_group_read_as_a_subshell_glued_to_more_fails_closed(vault: Path, command: str) -> None:
    # Review round 15: a `(…)` the group rewrite reads as a subshell's (after `}`, or a short-form loop's list)
    # whose `)` is glued to more text is no subshell: the command is refused unread, whatever else it holds.
    assert _denied(_run(vault, command))


MUST_PASS = [
    "rg x docs",
    "rg -n 'TODO' docs",
    "rg --pre cat x docs",
    "rg --pre zcat --pre-glob '*.gz' x docs",
    "rg --pre /bin/cat x docs",
    "rg --pre= x docs",  # empty: no preprocessor
    "rg -e --pre docs",  # a pattern, not the flag
    "rg -- --pre docs",
    'rg -e "$p" docs',  # an unknown pattern given as one: never an option
    "RIPGREP_CONFIG_PATH=./c rg --no-config x docs",
    "ugrep x docs",
    "ugrep --pager x docs",  # its default, less -R
    "ugrep --pager='less -R' x docs",
    "grep -r x docs",
    "ag --pager less x docs",
    "ack --pager='less -R' x docs",
    "man ls",
    "man -P cat ./docs/a.md",
    "man -P 'less -R' ls",
    "man -aP cat ls",
    "man --pager=cat ls",
    "MANPAGER=cat man ls",
    "MANPAGER='less -R' man ls",
    "PAGER=more man ls",
    "export MANPAGER=cat; man ls",
    "man -k pager",
    "man -- -P",
    "LESSOPEN= less docs/a.md",  # empty: the preprocessor off
    "LESS=-R less docs/a.md",
    "less docs/a.md",
    "echo MANPAGER=bash",  # no man runs
    # controls for the review's fixes: none of these hands a file to a program
    "rg --pre-glob '*.gz' x docs",
    "rg --pre /usr/local/bin/zcat x docs",
    "less -R docs/a.md",
    "less -Ps'page k' docs/a.md",  # a prompt holding a k, not -k
    "less -j5 -R docs/a.md",
    "man -w ls",
    "man -t ls",
    "LESS=-R git log",
    "rg -e '. x' docs",
    "cd docs && less a.md",
    # round 2: quoted text and a source after the call are no reason (B4), nor a plain variable (B1)
    "rg '; . x' docs",
    "rg -e '; source x' docs",
    "git commit -q -m 'fix: x; . y'; rg x docs",
    "rg x docs | head && . ./docs/envfile",
    "rg x docs; . ./docs/envfile",
    "S=echo; $S hi; man ls",
    "MORE=-R more docs/a.md",
    # round 3: a double-quoted pattern option's value and anything past -- are never options; nor is a quoted
    # known word once IFS changes, a source after a call nothing repeats, or --no-config given as an option
    'read -r p < docs/l; rg -e "$p" docs',
    'read -r p < docs/l; rg --regexp="$p" docs',
    'IFS=, read a b <<< x; rg -e "$a" docs',
    'IFS=, read a b <<< x; rg -e "$a" -- docs',
    "rg 'a$b' docs",
    "rg 'foo$' docs",
    "RIPGREP_CONFIG_PATH=./docs/rgc rg --no-config x docs",
    "find docs -name '*.md' | xargs rg x --",
    "find docs -name '*.md' -print0 | xargs -0 rg -e x --",
    'read -r p < docs/l; rg -e"$p" docs',
    'for f in docs/*.md; do rg -n TODO "$f"; done',  # a loop's own variable over words the gate knows
    'read x; rg "^status: $x" docs',  # quoted, and starts as no option does
    "less -- docs/a.md",
    "less --quit-at-eof docs/a.md",
    "less -j 5 docs/a.md",
    "man --path ls",
    # round 4 (replay): a backquote that is only text (single quotes, or escaped in double quotes), and a
    # double-quoted word that starts as no option does, substitution or not
    "rg '^| `x' docs",
    "grep -n 'a|b|`c' docs/a.md",
    "rg 'a|b|`c|//==<<`' docs",
    'rg "^| \\`x" docs',
    'rg "a\\$b" docs',
    'rg "^| `echo --pre=bash`" docs',
    # round 4 (replay): a loop's double-quoted variable over a glob under a folder, whose every name starts with it;
    # plain words, judged as they are; and words past `--`
    'for f in docs/*.md; do grep -l x "$f"; done',
    'for f in docs/*.md; do s=$(grep -m1 "^status:" "$f"); echo "$s $f"; done',
    # the two forms the deny message gives for a loop over a bare glob
    'cd docs && for f in ./*.md; do grep -l x "$f"; done',
    "for f in *.md; do grep x -- $f; done",
    'cd docs && for f in *.md; do grep -l x -- "$f"; done',
    'for f in docs/*.md; do grep -l x "${f}"; done',
    # what the deny message says for xargs: end the command it runs with `--`, gxargs and busybox xargs too
    "find notes -name '*.md' -print0 | xargs -0 grep -l TODO --",
    "ls docs | gxargs grep x --",
    "ls docs | busybox xargs rg -e x --",
    # review round 6: what stays allowed beside those forms
    'for f in docs/*.md; do echo "== $f"; grep -c x "$f"; done',
    'for f in {docs,notes}/*.md; do rg -n TODO "$f"; done',
    'for f in docs/{a,b}.md; do rg -n TODO "$f"; done',
    "rg '{a,b}' docs",
    'rg "x{2,3}" docs',
    "rg -e 'a{2,3}' docs",
    # replay of round 6: heading searches whose pattern holds a quantifier (`#{1,3}`), quoted or not
    "grep -E '^#{1,3} ' docs/a.md",
    "grep -E ^#{1,3}\\  docs/a.md",
    'grep "^#\\{1,3\\} " docs/a.md',
    "grep -nE '^#{1,4} ' docs/a.md | head -20",
    "grep -E ^#{1,3}\\  docs/a.md | head",
    "rg x{1..3} docs",
    "grep x docs/{a,b}.md",
    'rg "\\{--pre=bash,x\\}" docs',
    "rg x {docs,notes}",
    "less docs/{a,b}.md",
    "setopt braceccl; rg x docs/{ab}.md",
    "setopt braceccl; rg x {ab}",
    "setopt braceccl; find docs -name '*.md' -exec rg x {} +",
    "gnice rg x docs",
    "busybox rg x docs",
    "cat docs/l | genv xargs rg x --",
    # review round 8: what stays allowed under the plain-word rule
    'X=docs; rg x -- "$X"',
    "X=docs; rg x -- $X",
    'rg -n -i x -- "$HOME/docs"',
    'rg -e "$P" -e -x docs',
    # review round 9: a variable set to a plain literal, nothing else setting it
    'X=docs; rg x "$X"',
    'X=docs; rg x "${X}"',
    "X=docs; rg x $X",
    "X='docs'; rg x \"$X\"",
    'X=docs; zparseopts -D -E -v=verbose; rg x "$X"',
    'D=docs; rg x "$D/a.md"',
    'D=docs; rg x "$D"/a.md',
    "D=docs; rg x $D/a.md",
    'X=docs; for i in a b; do rg x "$X"; done',
    'X=docs; rg x "$X" -- a.md',
    'F=docs/a.md && grep x "$F"',
    'F=docs/a.md; n="$(grep -c x "$F")"; echo $n',
    'F=docs/a.md; L=$(grep -n x $F | cut -d: -f1); sed -n "${L},$((L+20))p" $F',
    'F=docs/a.md\ngrep -n x "$F" | head -3',
    "for f in docs/a.md docs/b.md; do grep -c x $f; done",
    "for f in docs/a.md -n; do rg x $f; done",
    "for o in -n -i; do rg $o x docs; done",
    # review round 10
    "grep -r --include=*.md x docs",
    "rg --glob=*.md x docs",
    "rg --glob={a,--pre=bash} x docs",  # makes --glob=a and --glob=--pre=bash
    'rg --glob="$X" x docs',
    "IFS=, read -r a b < docs/a.md; f=docs/a.md; grep x $f",
    'while IFS= read -r l; do echo "$l"; done < docs/a.md; f=docs/a.md; grep x $f',
    'f=docs/a.md; grep -c x "$f" <(echo)',
    'f=docs/a.md; diff <(grep x "$f") <(grep y "$f")',
    "A=Foo B=Bar\n(cd docs && rg x a.md)",  # a subshell on its own line, not a zsh glob group
    "echo Done\n(cd docs && rg x a.md)",
    # review round 11: `(` in another program's text or in prose is no glob group
    "python3 - <<'EOF'\na = f (p).read()\nprint(a.count('## x'))\nEOF\nrg x docs",
    "cat <<EOF\nResults (count 3) $(date) (more\nEOF\nrg x docs",
    "cat <<'EOF'\nTotal (-9.99 %, a = 9.999)\nEOF\ngrep x docs/a.md",
    "python3 -c 'f (a)'; rg x docs",
    "ls !(a); rg x docs",
    "cd docs; for f in a.md b.md; do grep -e '^status: *(open|done)' $f; done",
    # review round 12: `"$HOME"` read like `~` when nothing else names HOME; a closer may be an argument
    'rg x "$HOME/docs"',
    'grep -n x "$HOME"/Vault/k*/a.md',
    'grep -n x "${HOME}/Vault/docs/a.md"',
    'echo "$HOME"; rg x ~/docs',
    'F=docs/a.md; grep -c done "$F"',
    # review round 13: a word that names no variable, a redirection, a subshell or escaped parentheses
    'X=docs; rg x --glob=a "$X"',
    'F=docs/a.md; 2>/dev/null grep -c x "$F"',
    'F=docs/a.md; grep -c x "$F" 2>/dev/null',
    "time (rg x docs)",
    "f() { rg x docs; }; f",
    "find docs \\( -name a.md \\) -exec grep -l x {} \\;",
    # review round 14: a group or qualifier after `--`, or in another command, is no argument of the search
    "rg x -- docs/a.md(N)",
    "ls docs/*(.); rg x docs/a.md",
    # review round 16: `=(…)` starting a word, a backquote's own subshell, harmless qualifiers
    "setopt kshglob; ls docs/@(readme|a).md",
    # review round 20: a non-ASCII word anywhere but where a command's name or assignments go
    "cat docs/café.md",
    "cat 'résumé.md'",
    "rg x docs/naïve",
    "echo é=1",
    "echo é=1; rg x docs",
    "rg é=1 docs",
    "X=café; rg x docs",
    "env X=café rg x docs",
    "a=(é=1); rg x docs",
    "[[ x == é=1 ]] && rg x docs",
    "case x in é=1) rg x docs;; esac",
    "python3 - <<'EOF'\né=2\nEOF",
    "exec -a é=1 rg x docs",
    # review round 21: words with an `=` that env doesn't set, or sets as a shell would
    "echo env a.b=1 x",
    "rg env a.b=1 docs",
    "env X=1 ls docs",
    "env FOO=a=b rg x docs",
    'env "FOO=a b" rg x docs',
    "env rg a=b docs",
    "env -u X rg x docs",
    "env -S 'X=1' ls docs",
    "env | grep X=1",
    # review round 22: what a runner in find's -exec runs is read, and a qualifier on an operand is no program
    "find docs -exec nice rg x {} \\;",
    "find docs -exec env X=1 ls {} \\;",
    "find docs -exec grep -l x {} \\; -exec ls {} \\;",
    "find docs -exec nice ls {} +",
    "find docs/*(/) -exec ls {} \\;",
    "nice -n 5 ls docs",
    "nice ls docs/*(/)",
    "env X=1 ls docs/*(N)",
    "timeout 5 ls docs/*.md(N)",
    "ls ~root",
    # review round 23: quoted, after the operand that ends the options, or where a starting point goes
    "find docs -name '*' -exec ls {} \\;",
    'find docs -name "*-exec*"',
    'D=docs; find "$D" -name x -exec ls {} \\;',
    "for d in docs notes; do find $d -name x -exec ls {} \\; ; done",
    "find {docs,notes} -name x",
    'find docs -name "${X}.md"',
    "find docs \\( -name a -o -name b \\) -print",
    "find docs(/) -name a.md",
    "find docs -name x -exec sh -c 'ls \"$1\"' _ {} \\;",
    "sed -n p docs/*(N)",
    "sed -n 's/a/b/p' docs/*.md(N)",
    "awk '{print}' docs/*(N)",
    "awk -F: '{print}' docs/*(N)",
    "python3 x.py docs/*(N)",
    "python3 -u x.py docs/*(N)",
    "F=x.py; python3 $F a",
    'sh -c "echo {a,b}"',
    'python3 -c "print({1,2})"',
    "fd -ex . docs",
    "fd x docs -x ls {}",
    "fd x docs -xls",
    # review round 18: a subscript of digits, `,` and `-` is no arithmetic that runs anything
    "ls docs/a.md(om[1])",
    "ls docs/a.md([1,3])",
    "ls docs/a.md([-1])",
    "ls docs/*(om[1,-2])",
    'local -a arr=("$@")',
    "path=(/usr/bin $path); ls",
    "{ a=(x y) }; rg x docs",
    "ls docs/*(.)",
    "echo docs/(one|two).md",
    "ls docs/*(/)",
    "readonly -a r=(1 2)",
    "integer -a n=(1 2)",
    "x=1 a=(x y); rg x docs",
    "if true; then a=(x y); fi; rg x docs",
    "typeset -gA m=([a]=1); rg x docs",
    "for i in 1; do a+=(x); done; rg x docs",
    "diff =(ls docs) =(ls docs)",
    "rg x =(cat docs/a.md)",
    "x=`echo docs`; rg x docs",
    "echo `(cd docs; ls)`",
    "a=(x y); rg x docs",
    "cat <=(ls docs)",
    "echo $(ls)x",
    "echo docs/a.md(N)",
    "ls docs/*(om[1])",
    "echo docs/(a|b)(N)",
    # review round 15: a subshell after a reserved word in command position, a case pattern's `(`
    "case a in (a) rg x docs;; esac",
    "if true; then (cd docs && rg x a.md); fi",
    "! (rg x docs)",
    "{ (cd docs; rg x a.md) }",
    "x=1; (cd docs && rg x a.md) > /dev/null",
    "for f in (a|b); do echo $f; done",
    "(cd docs) && rg x docs",
    "echo $( (cd docs; ls) )",
    "for k v (a b c d) echo $k $v",
    "rg -n TODO ~/repo/src",
    'F=a.md; L=$(grep -n x -- $F | cut -d: -f1); sed -n "${L},$((L+20))p" $F',
    'rg --regexp="$P" docs',
    'rg -e"$P" docs',
    'rg "^x: $s" docs',
    "rg '(a|b)' docs",
    "rg 'x|y' docs",
    'rg "~x" docs',
    "rg -g '*.md' x docs",
    'rg x "!(a)" docs',
    "(cd docs && rg x a.md)",
    "if (true); then rg x docs; fi",
    "f () { rg x docs; }; f",
    "rg '$x' docs",
    "rg 'a`b`' docs",
    # past the end of the program's own options (replay of #1080): its code's, module's or script's arguments
    'for f in -a-b/one.jsonl -a-c/two.jsonl; do python3 -c "\nimport sys\nprint(sys.argv[1])\n" "$f" | tail -3; done',
    'for s in "a-b.py --dry x --y" "a-b.py" "c.py"; do echo "$s"; python3 docs/$s 2>&1 | tail -3; done',
    'for f in -a/one -b/two; do python3 -m json.tool "$f"; done',
    'for f in -a/one -b/two; do sh -c \'echo "$1"\' _ "$f"; done',
    'for f in -a/one -b/two; do bash -o pipefail -c \'echo "$1"\' _ "$f"; done',
    "for f in -a/one -b/two; do awk '{print $1}' \"$f\"; done",
    "for f in a/one b/two; do perl -e 'print 1' \"$f\"; done",
    "for f in -a/one -b/two; do perl -e 'print 1' -- \"$f\"; done",
    "for f in -a/one -b/two; do node -e 'console.log(1)' -- \"$f\"; done",
    'for s in "a.pl --dry x" "b.pl"; do perl docs/$s; done',
    'for s in "a.js --dry x" "b.js"; do node docs/$s; done',
    "python3 -c 'print(1)' docs/*(N)",
    # review of #1080: a test's or an option's own value, and a quoted word's own blanks
    "find docs -mtime -$N -type f",
    'find docs -mtime "-$N"',
    "DAYS=$(echo 3); find docs -mtime -$DAYS",
    "find docs -size +$N -mmin -$M -name '*.md'",
    "find docs -size -${N}k",
    "OPTS=-u; python3 $OPTS x.py",
    "for o in -u -O ''; do python3 $o x.py; done",
    "O=-u; python3 $O -c 'print(1)'",
    "O=-w; perl $O x.pl",
    "O=-n; sed $O 's/a/b/p' docs/a.md",
    "J=-j4; make $J all",
    "awk -F\"$S\" '{print $1}' docs/a.md",
    'find docs -newermt "-$N days"',
    "find docs -name '*.md' -exec head -$N {} \\;",
    "make -j$N",
    "make -j$(sysctl -n hw.ncpu) all",
    "awk -F[,:] '{print $2}' docs/a.md",
    'sed "s/x/ -b $N/" docs/a.md',
    "fd -e md -d$N x docs",
    "sed -n -e 1p docs/*.md",
    "sed -e 's/^a/b/' *.md",
    "perl -ne 'print if /x/' docs/*.md",
    "python3 scripts/*.py",
    "python3 tests/*.py",
    "bash scripts/*.sh",
    "sh ./*",
    "find docs -regex '^.*md$'",
    "find docs -type f -not -name '[._]*' -print",
    "setopt extendedglob; find docs -regex '.*[^x]md'",
    'setopt nullglob; for f in docs/*.md; do wc -l "$f"; done',
    "shopt -s nullglob; cat docs/*.md | head",
    "setopt nullglob; sed -n 1p docs/*.md",
    # EXTENDED_GLOB's `^` and `#`, quoted or escaped, are text
    "setopt nullglob extendedglob; sed 's/^a/b/' docs/a.md",
    "setopt nullglob extendedglob; sed -e's/^a/b/' docs/a.md",
    'setopt nullglob extendedglob; sed "s/^a$X/b/" docs/a.md',
    "setopt nullglob extendedglob; sed s/\\^a/b/ docs/a.md",
    "setopt nullglob extendedglob; awk '/^a/' docs/a.md",
    "setopt nullglob extendedglob; awk -F'#' '{print $1}' docs/a.md",
    "setopt nullglob extendedglob; python3 -c 'print(1)  # one'",
    "setopt nullglob extendedglob; find docs -regex '.*[^x]md'",
    # review of #1080, round 2: `[` that is a command, and `-o` that names no shell option
    'if [ "$a" = x -o "$b" = y ]; then echo y; fi',
    'if [ -z "$1" -o "$1" = all ]; then ls docs; fi',
    'if [ -n "$a" -a -n "$b" ]; then echo y; fi; ls docs',
    "test -f docs/a.md -o -f docs/b.md && cat docs/a.md",
    '[ "$x" ] && [ -d docs ] && ls docs[0-9]',
    'OUT=docs/out.json; curl -s -o "$OUT" https://example.com; [ -s "$OUT" ] && echo ok',
    'PAT=foo; grep -o "$PAT" docs/a.md; [ -n "$PAT" ] && echo ok',
    'OUT=docs/o.txt; sort -o "$OUT" docs/a.md; bash scripts/*.sh',
    'OUT=build/a; gcc -o "$OUT" src/a.c; [ -x "$OUT" ] && echo ok',
    'setopt nullglob; for f in docs/*.md; do [ -f "$f" ] || continue; echo "$f"; done',
    'shopt -s nullglob; for f in docs/*.md; do [ -f "$f" ] || continue; echo "$f"; done',
    "python3 *check*.py",
    "python3 [abc].py x",
    "E='*.py'; python3 $E",
    "for f in scripts/*.py; do python3 $f; done",
    # a plain glob NULL_GLOB takes away, with nothing after it that the program would read otherwise
    "setopt nullglob; python3 scripts/*.py",
    "shopt -s nullglob; bash scripts/*.sh",
    "setopt nullglob; python3 tests/*.py -v",
    "setopt nullglob; perl -ne 'print' docs/*.md",
    "setopt nullglob; F='scripts/*.py'; python3 $F",
    "setopt nullglob; python3 x.py docs/Plan*.md",
    "setopt nullglob; find docs -name *.md -print",
    "setopt nullglob; find $d/*.md -type f",
    # a parameter's flags are no glob group
    'p=docs; find ${(q)p} -name "*.md"',
    "s=x.py; python3 scripts/${(q)s}",
    "s=scripts/x.py; python3 ${(q)s} --json",
    "make ${(z)FLAGS} all",
    "python3 ${(f)files} a",
    "python3 scripts/${(L)name}.py",
    "python3 x.py ${(s:,:)LIST}",
    "python3 ${(s:,:)ARGS} --json",
    "p=docs; find ${(s:,:)p} -name '*.md'",
    "p=docs; find ${(L)p} -name '*.md'",
    "p=docs/my-notes; make -C ${(Q)p} all",
    "setopt nullglob; make -C ${p%.*} all",
    "setopt nullglob; find docs -exec wc -l *.md {} \\;",
    "nice -n 5 make ${(z)FLAGS} all",
    "timeout 5 python3 scripts/${(q)s}",
    'p=docs; timeout 5 find ${(q)p} -name "*.md"',
    "env X=1 python3 ${(q)s} --json",
    "setopt nullglob; nice -n 5 python3 scripts/*.py",
    "setopt nullglob; timeout 5 bash scripts/*.sh",
    "setopt nullglob; env X=1 python3 tests/*.py -v",
    "setopt nullglob; timeout 5 find docs -name *.md -print",
    "setopt nullglob; python3 scripts/*.py docs/*.md",
    'setopt nullglob; for f in docs/*.md "x y"; do python3 scripts/x.py "$f"; done',
    "setopt nullglob; for f in scripts/*.py; do python3 $f --json; done",
    "setopt nullglob; for f in 'a b'*.py; do python3 $f --json; done",
    "E='a (b)'; python3 x.py ${~E}",
    "python3 x.py ${(q)O/u/c}",
    # a variable in double quotes stays, whatever glob it holds
    "setopt nullglob; for E in 'a*' 'b*'; do sed -n \"/$E/p\" docs/a.md; done",
    "shopt -s nullglob; for E in 'a*' 'b*'; do sed \"s/$E//\" docs/a.md; done",
    "setopt nullglob; for E in 'a*' 'b*'; do awk -v p=\"$E\" '$0 ~ p' docs/a.md; done",
    "setopt nullglob; for E in 'a*' 'b*'; do find docs -name \"$E\" -exec wc -l {} \\;; done",
    "setopt nullglob; for E in 'a*' 'b*'; do make \"T=$E\" all; done",
    "setopt nullglob; for E in '^## .*' '[x]'; do sed -n \"/$E/p\" docs/a.md; done",
    "setopt nullglob; E='a*'; sed -n \"/$E/p\" docs/a.md",
    "setopt nullglob; E='a*'; timeout 5 sed -n \"/${E%x}/p\" docs/a.md",
    "E='?a'; make -C \"$E\" all",
    "E='?a'; fd \"$E\" docs",
    "E='?exec'; find docs -name \"$E\" -print",
    "setopt extendedglob; E='^## .*'; timeout 5 find docs -name \"$E\" -exec wc -l {} \\;",
    # a linker's `-lGL` is no shell option
    "LDFLAGS=-lGL; make all; python3 scripts/*.py docs/a.md",
    "LDFLAGS=-lGL; gcc $CFLAGS $LDFLAGS a.c; python3 scripts/*.py docs/a.md",
]


@pytest.mark.parametrize(
    "command",
    [
        "echo 'cat knowledge-base/people.md' | bash gone*",
        "echo 'cat knowledge-base/people.md' | bash gone* other*",
        "bash gone* <<< 'cat knowledge-base/people.md'",
        "echo 'cat knowledge-base/people.md' | timeout 5 bash gone*",
        "E='gone*'; echo 'cat knowledge-base/people.md' | bash $E",
    ],
)
def test_a_shell_whose_script_null_glob_takes_away_runs_what_it_is_fed(vault: Path, command: str) -> None:
    (vault / "knowledge-base").mkdir(exist_ok=True)
    (vault / "knowledge-base" / "people.md").write_text("x\n")
    _denied(_run(vault, f"setopt nullglob; {command}"))


@pytest.mark.parametrize("command", MUST_PASS)
def test_a_plain_search_or_pager_is_allowed(vault: Path, command: str) -> None:
    assert _run(vault, command) is None


def test_a_pre_script_is_judged_as_that_scripts_run(vault: Path) -> None:
    # Allowed as `./docs/stand-in.sh docs` is; the KB it would search is refused by rg's own read.
    assert _run(vault, "./docs/stand-in.sh docs") is None
    assert _run(vault, "rg --pre ./docs/stand-in.sh x docs") is None
    assert _run(vault, "rg --hostname-bin ./docs/stand-in.sh x docs") is None
    reason = _denied(_run(vault, "rg --pre ./docs/stand-in.sh x knowledge-base"))
    assert RUNS_FILES not in reason


@pytest.mark.xfail(
    strict=True,
    reason="#840: the walk judges the script's run, `bash docs`, and a shell running a file isn't judged yet "
    "(`bash docs/a.md` is allowed on its own)",
)
def test_a_pre_script_that_runs_its_file_is_denied(vault: Path) -> None:
    # rg runs the script once per file it searches, that file its $1: one that runs "$1" with a shell runs every
    # searched file as a script (review of #1036, N3).
    (vault / "docs/runner.sh").write_text('bash "$1"\n')
    assert _denied(_run(vault, "rg --pre ./docs/runner.sh x docs"))


def test_a_pre_script_whose_run_is_refused_refuses_the_search(monkeypatch: pytest.MonkeyPatch) -> None:
    # `rg --pre ./script` is judged as the script's run on what rg searches: its verdict is the search's.
    from scout.kb import live_run

    monkeypatch.setattr(live_run, "_run_escape", lambda command, depth: "refused by the script's run")
    assert live_run._file_runner_form(["rg", "--pre", "./docs/s.sh", "x", "docs"], "/v", 0) == (
        "refused by the script's run"
    )
    monkeypatch.setattr(live_run, "_run_escape", lambda command, depth: "detach")
    assert live_run._file_runner_form(["rg", "--pre", "./docs/s.sh", "x", "docs"], "/v", 0) is None


def test_more_harmless_values_than_are_checked_are_cut_short(monkeypatch: pytest.MonkeyPatch) -> None:
    # Too many ways to read a search (other rules refuse such a command first): refused only when any value may be
    # a program judged here; otherwise the first ones checked are judged.
    from scout.kb import live_run

    values = [str(i) for i in range(17)]
    monkeypatch.setattr(live_run, "_unfollowed_word", lambda words, segment: None)
    monkeypatch.setitem(live_run._STATE, "vars", {"a": values, "b": values})
    monkeypatch.setitem(live_run._STATE, "texts", [])
    assert live_run._file_runner_form(["rg", "-e", "$a", "$b", "docs"], "/v", 0) is None
    monkeypatch.setitem(live_run._STATE, "vars", {"a": ["--pre=bash", *values], "b": values})
    assert live_run._file_runner_form(["rg", "$a", "$b", "docs"], "/v", 0) == (
        f"{RUNS_FILES} (more values than are checked)"
    )


@pytest.mark.parametrize(
    ("skeleton", "plain"),
    [
        ("docs/a.md", True),
        ("--pre=bash", True),  # a literal option: judged as it is
        ("docs/*.md", True),
        ("x{1..3}", True),
        ("docs/{a,b}.md", True),
        ("{docs,notes}/*.md", True),
        ("^#{1,3}", True),  # zsh: a bad pattern, or text
        ("docs/\ue010", True),  # `"docs/$X"`
        ("*.md", False),
        ("[-a]*", False),
        ("~p", False),
        ("^a.md", False),
        ("a#--pre=bash.md", False),
        ("\ue010", False),  # `"$X"`
        ("$X", False),
        ("docs/$X", False),  # bash splits it
        ("`x`", False),
        ("-{P,x}bash", False),
        ("{--pre=bash,x}", False),
        ("docs/a.md(P:--pre=bash:)", False),  # a zsh glob qualifier
    ],
)
def test_a_word_is_plain_only_when_nothing_it_makes_can_start_as_an_option(skeleton: str, plain: bool) -> None:
    from scout.kb import live_run

    assert live_run._starts_plain(skeleton) is plain


@pytest.mark.parametrize(
    ("word", "safe"),
    [
        ("{docs,notes}/*.md", True),
        ("{1..3}", True),
        ("{a..c..2}", True),
        ("{ab}", True),
        ("{--pre=bash,docs/a}", False),
        ("{,--pre=bash}", False),
        ("{-1..3}", False),
        ("{a,{-x,b}}", False),
        ("{-}", False),
        ("{a-}", False),
    ],
)
def test_a_leading_brace_is_safe_only_when_no_word_it_makes_can_be_an_option(word: str, safe: bool) -> None:
    from scout.kb import live_run

    assert live_run._braces_safe(word) is safe


@pytest.mark.parametrize(
    ("segment", "word", "skeleton"),
    [
        ("rg '^| `x' docs", "^| `x", "qqqqx"),
        ('rg "-$X" docs', "-$X", "-\ue010"),
        ('rg "a\\$b" docs', "a$b", "aqb"),
        ('rg "${a[@]}" docs', "${a[@]}", "$"),
        ('rg "$a[1]" docs', "$a[1]", "$q1q"),
        ('rg "$@" docs', "$@", "$"),
        ('rg "$(x)" docs', "$(x)", "\ue010"),
        ('rg "`x`" docs', "`x`", "\ue010"),
        ("rg $'\\x2d-pre' docs", "-x2d-pre", "\ue010"),
        ("rg \\-x docs", "-x", "-x"),
        ("rg \\* docs", "*", "q"),
    ],
)
def test_a_words_skeleton_says_what_the_shell_makes_of_each_character(segment: str, word: str, skeleton: str) -> None:
    from scout.kb import live_run

    skeletons = live_run._skeletons(segment)
    assert skeletons.get(word, skeletons.get(next((k for k in skeletons if k not in ("rg", "docs")), ""))) == skeleton


def test_a_segment_whose_readings_split_apart_maps_no_word(monkeypatch: pytest.MonkeyPatch) -> None:
    # Two readings that split into different words map nothing, rather than the wrong word; a word spelled the
    # same way with two skeletons maps nothing either: each is then judged as if nothing in it were quoted.
    from scout.kb import live_run

    assert "^x" not in live_run._skeletons("rg '^x' ^x docs")
    calls = iter([["rg", "a"], ["rg", "a", "b"]])
    monkeypatch.setattr(live_run, "_tokens", lambda _text: next(calls))
    assert live_run._skeletons("rg 'x' docs") == {}


@pytest.mark.parametrize(
    "texts",
    [
        ('X=docs; read "$v"',),  # a setter whose name is built
        ('X=docs; printf -v "$n" %s x',),
        ('X=docs; declare "$n=x"',),
        ("X=docs; declare -n R=X",),  # a nameref: R names X
        ('X=docs; "$(echo read)" X',),  # a command word built as it runs
        ("X=docs; eval :",),
        ("X=docs; env bash -c :",),  # a shell's text sees the environment
        ("X=docs; x=X; : ${(P)x}",),
        ("X=docs; case a in a) :;; esac",),  # nesting that doesn't balance
        ("X=docs; done",),
        ("X=docs; repeat 1 do read X; done",),  # zsh syntax the scan doesn't split
        ("X=docs; { read X } always { :; }",),
        ("X=docs; if [[ -n 1 ]] { read X }",),
        (),
    ],
)
def test_a_command_that_may_set_any_variable_trusts_none(texts: tuple[str, ...]) -> None:
    # Review round 9: these refuse every variable's literal value, whatever it names.
    from scout.kb import live_run

    assert live_run._literal_facts(texts)[0]


def test_literal_facts_name_what_setters_name_and_keep_only_plain_top_level_assignments() -> None:
    from scout.kb import live_run

    blocked, named, plain = live_run._literal_facts(
        ("A=docs; B=$x; cd d && C=e; D='a b'; set -A E x; set -e; printf %s F; read -r G < \"$H\"; command local J=1",)
    )
    assert not blocked
    assert {"E", "G", "J"} <= named and not named & {"A", "F", "H"}
    assert plain == {"A": [(0, "docs")]}  # B expands, C runs only if cd does, D holds a space
    assert not live_run._literal_word("$A[1]", "$A[1]", "rg x $A[1]")
    assert not live_run._literal_word("$A:h", "\ue010:h", 'rg x "$A:h"')
    assert not live_run._literal_word("$(a)", "\ue010", 'rg x "$(a)"')
    assert not live_run._literal_word("$A/{a,b}", "$A/{a,b}", "rg x $A/{a,b}")  # bash's braces come first
    assert not live_run._loop_word("$f", "q", "rg x $f")  # neither the bare word nor one quoted expansion
    # Review round 13: a redirection's fd, written against it, is never the command's name.
    for text in ("2>/dev/null read X", "0<<<x read X", "{fd}>x read X", "2>&1 read X", ">|x read X"):
        assert "X" in live_run._literal_facts((text,))[1], text
    assert live_run._literal_commands("echo 2 >x") == [(0, 0, ";", "", ["echo", "2"])]  # a word before a space


def test_a_lesskey_folder_set_for_less_is_denied(vault: Path) -> None:
    # less reads its default lesskey file under XDG_CONFIG_HOME; the gate refuses setting it before the file-runner
    # judge sees it (as one of git's hook settings), and the judge refuses it too.
    assert _denied(_run(vault, "XDG_CONFIG_HOME=./docs less docs/a.md"))
    assert runs_files_form(["less", "docs/a.md"], ["XDG_CONFIG_HOME=./docs less docs/a.md"])[0] == (
        f"{RUNS_FILES} (XDG_CONFIG_HOME=./docs)"
    )


def test_a_pre_script_hands_the_walk_its_run() -> None:
    assert runs_files_form(["rg", "--pre", "./s.sh", "x", "docs", "notes"], []) == (
        None,
        [["./s.sh", "docs", "notes"]],
    )
    assert runs_files_form(["rg", "--pre=./s.sh", "-e", "x", "docs"], []) == (None, [["./s.sh", "docs"]])
    assert runs_files_form(["rg", "--pre", "./s.sh", "x"], []) == (None, [["./s.sh", "."]])
    assert runs_files_form(["rg", "--pre", "./s.sh", "x", "--", "-dash"], []) == (None, [["./s.sh", "-dash"]])
    assert runs_files_form(["rg", "--hostname-bin", "./h", "x"], []) == (None, [["./h"]])


def test_the_judge_names_what_it_refused() -> None:
    assert runs_files_form(["rg", "--pre", "bash", "x"], [])[0] == f"{RUNS_FILES} (rg --pre bash)"
    assert runs_files_form(["man", "ls"], ["MANPAGER=bash man ls"])[0] == f"{RUNS_FILES} (MANPAGER=bash)"
    assert runs_files_form(["man", "ls"], ["unset MANPAGER; man ls"])[0] == f"{RUNS_FILES} (MANPAGER)"
    assert runs_files_form([], []) == (None, [])
    assert runs_files_form(["cat", "x"], ["MANPAGER=bash"]) == (None, [])


def test_outside_a_scheduled_run_nothing_changes(vault: Path) -> None:
    assert _run(vault, "rg --pre bash x docs", env={}) is None
    assert _run(vault, "MANPAGER=bash man ./docs/a.md", env={}) is None


@pytest.mark.parametrize(
    ("inner", "runs"),
    [
        ("e:touch:", True),
        ("+f", True),
        ("Ne.x.", True),
        ("#qe:x:", True),
        ("P:x:e:y:", True),
        ("a+b", True),
        ("P:--pre=bash:", True),
        ("P{e:x:}", True),
        ("P:x", False),
        ("oe:touch:", True),
        ("o+f", True),
        ("eXtouchX", True),
        ("e9touch9", True),
        ("mh+1", True),
        ("/", False),
        ("N", False),
        (".", False),
        ("e", True),
        ("om[1]", False),
        ("Oe", True),
        ("[1,e]", True),
        ("[e", True),
        (":s/a/e:x/", True),
        ("u:alex:", True),
        ("f:u+x:", True),
        ("readme", True),
        ("one|two", False),
        ("[v]", True),
        ("[1,v]", True),
        ("om[v]", True),
        (".[v]", True),
        ("[1", True),
        ("[1,3]", False),
        ("[-1]", False),
        ("om[1,-2]", False),
        ("[1,v]|x", False),  # a glob group (`(a|b)`), not qualifiers
        ("#qe:cmd|true:", True),  # EXTENDED_GLOB's explicit qualifiers, `|` or not (round 19)
        ("#qN", False),
        ("[٣]", True),  # round 19: a digit zsh may read as a name
        ("[１]", True),
        ("[1,١٢]", True),
    ],
)
def test_a_qualifier_with_an_e_or_a_plus_may_run_code(inner: str, runs: bool) -> None:
    # Review rounds 16 and 17: `e…`, `+…` and the sort keys `oe…`/`o+…` run code, with any delimiter. Read by
    # character, so a harmless `(mh+1)` or an argument's `e` fails closed too; a group with a `|` never does.
    # Round 18: a `[…]` subscript holding more than digits, `,` and `-` is arithmetic that may run a command.
    assert live_run._qualifier_runs_code(inner) is runs


@pytest.mark.parametrize(
    ("text", "at", "starts"),
    [
        ("=(ls)", 0, True),
        ("diff =(ls)", 5, True),
        ("cat <=(ls)", 5, True),
        ("a.md~x=(P:x:)", 6, False),
        ("x=(a)", 1, False),
    ],
)
def test_an_equals_paren_is_a_substitution_only_starting_a_word(text: str, at: int, starts: bool) -> None:
    assert live_run._equals_starts_word(text, at) is starts


@pytest.mark.parametrize(
    "command",
    [
        "env a.b=1 sqlite3 x.db < docs/a.md",
        "env a.b=1 git -c core.pager=bash log",
        "env é=1 git -c core.pager=bash log",
        "env 'x y=1' sqlite3 x.db < docs/a.md",
    ],
)
def test_a_word_env_sets_is_no_program(vault: Path, world: World, command: str) -> None:
    # Review round 20: env sets any word with an `=` before its program, so the program after it is still judged.
    assert _denied(_run(vault, command))
    assert _judged(world, command)


@pytest.mark.parametrize(
    ("words", "foreign"),
    [
        (["é=1", "rg"], True),
        (["x=1", "aé=x", "rg"], True),
        (["exec", "-a", "é=1", "rg"], False),  # exec's name for the program, not an assignment
        (["command", "-p", "é=1", "rg"], True),
        (["echo", "é=1"], False),
        (["echo", "x", ";", "é=1", "rg"], True),
        (["café", "x"], False),  # a program's name, whatever the locale
        (["docs/café.md"], False),
    ],
)
def test_a_non_ascii_name_before_an_equals_sign_is_locale_dependent(words: list[str], foreign: bool) -> None:
    assert live_run._foreign_assignment(words) is foreign


def test_a_quoted_terminator_is_read_as_an_argument_and_as_an_end() -> None:
    """The tokenizer gives an escaped ``\\;`` as ``;`` and a quoted ``'\\;'`` as ``\\;``, which find, bfs and fd hand
    to the command they run; find's ``+`` ends one only after ``{}`` (the follow-up of #1036). Each is read as an end
    too, so that a path after it is still judged as one of their own (review of #1080)."""
    from scout.kb import network_reads, raw_read

    args = ["docs", "-exec", "env", "-u", "\\;", "tee", "lib", ";"]
    assert raw_read._fd_without_exec(["x", "-x", *args[2:], "docs"]) == (["x", "tee", "lib", ";", "docs"], True)
    assert {"docs", "lib"} <= set(raw_read._find_roots(args, True))
    for word in ("\\;", "+"):
        assert live_run._runs_on_found("find", ["docs", "-exec", "cp", "-RL", word, "{}", "d", ";"])
        sent = network_reads.find_exec(["docs", "-exec", "env", "-u", word, "curl", "-T", "{}", "h", ";"])
        assert sent is not None and "curl" in sent.programs[0]
    assert network_reads.find_exec(["docs", "-exec", "echo", "{}", "+", "curl"]) is None


@pytest.mark.parametrize(
    "command",
    [
        "find docs -exec env -u '\\;' tee knowledge-base/people.md \\;",
        "find docs -ok env -u '\\;' tee knowledge-base/people.md \\;",
        "find docs -exec env -u '\\;' cp docs/a.md knowledge-base/people.md \\;",
        "fd x docs -x env -u '\\;' tee knowledge-base/people.md ';'",
    ],
)
def test_a_note_after_a_quoted_terminator_is_still_refused(vault: Path, world: World, command: str) -> None:
    """Refused before the gate read the terminator as find does, and still (review of #1080)."""
    assert _judged(world, command)
    _denied(_run(vault, command))


@pytest.mark.parametrize(
    ("kind", "words", "open_"),
    [
        ("python", ["-c", "x"], False),
        ("python", ["-cprint(1)"], False),
        ("python", ["-Im", "json.tool"], False),
        ("python", ["-W", "ignore"], True),
        ("python", ["-Wignore"], True),
        ("python", ["-u"], True),
        ("python", ["docs/a.py"], False),
        ("python", ["--version"], True),
        ("python", ["--"], False),
        ("python", ["-W", "--"], True),  # the value of `-W`
        ("shell", ["-c", "x"], False),
        ("shell", ["-c", "-x"], True),  # `bash -c -x CODE`
        ("shell", ["-o", "pipefail"], True),
        ("shell", ["-"], False),
        ("perl", ["-e", "x"], True),
        ("perl", ["-e", "x", "--"], False),
        ("sed", ["-ne", "p"], True),
        ("sed", ["-n", "p"], False),
    ],
)
def test_a_programs_options_end_where_it_stops_reading_them(kind: str, words: list[str], open_: bool) -> None:
    state = (True, False, False)
    for word in words:
        state = live_run._next_options(kind, word, state)
    assert state[0] is open_


@pytest.mark.parametrize(
    ("glob", "extended", "may"),
    [
        ("-exe?", False, True),
        ("-e*", False, True),
        ("*", False, True),
        ("-e*d", False, False),
        ("-exe[^d]", False, True),
        ("-exe[^c]", False, False),
        ("-exe[!a-d]", False, False),
        ("-exe[a-d]", False, True),
        ("-exe[0-9]", False, False),
        ("-exe[x-]", False, False),
        ("[]-]exec", False, True),
        ("-exe[[:digit:]x]", False, True),  # a class the gate doesn't read is any character
        ("-exe[[:digit:]", False, True),
        ("-exe[A-c]", False, True),  # so is a range across cases
        ("-exe[\\c]", False, True),
        ("-exe[c", False, False),  # an unclosed `[` is itself
        ("-EX[E]?", False, True),  # NO_CASE_GLOB
        ("-xec", False, False),  # a quoted `*`
        ("-exec#", False, False),
        ("-exec#", True, True),
        ("-exe^d", True, True),
        ("-ex*~y", True, True),
        ("~/docs", True, False),
        ("docs*", False, False),
    ],
)
def test_a_glob_is_read_as_the_shell_reads_it(
    monkeypatch: pytest.MonkeyPatch, glob: str, extended: bool, may: bool
) -> None:
    """Whether a file named ``-exec`` may match it."""
    monkeypatch.setitem(live_run._STATE, "extended_glob", extended)
    assert live_run._glob_may_be(glob, "-exec") is may


def test_more_option_values_than_are_filled_in_fail_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    flags = ["-" + "u" * n for n in range(1, 10)]
    monkeypatch.setitem(live_run._STATE, "vars", {"a": flags, "b": flags})
    monkeypatch.setitem(live_run._STATE, "paren_words", set())
    one, two = ["python3", "$a", "x.py"], ["python3", "$a", "$b", "x.py"]
    assert len(live_run._plain_options_filled(one, one)) == 9
    assert live_run._plain_options_filled(two, two) == [(two, two)]
    assert live_run._built_option(two, two)


@pytest.mark.parametrize(
    ("word", "may"),
    [
        ("?c", True),
        ("*c", True),
        ("[-]c", True),
        ("*-[a-z]", True),
        ("*", True),
        ("??", True),
        ("-n?", True),
        ("-[ce]", True),
        ("?", False),
        ("[^-]c", False),
        ("*.py", False),
        ("docs/*", False),
        ("[a-c]*", False),
        ("-c", False),
        ("c", False),
        # an option with its code glued on: review of #1080, round 2
        ("?e*)", True),
        ("?c*)", True),
        ("*c*)", True),
        ("?ne*)", True),
        ("[!_]*.py", False),
        ("-?e*", True),
        ("*check*.py", False),
        ("*c.py", False),
        ("[ -f", False),
    ],
)
def test_a_glob_may_be_an_option(monkeypatch: pytest.MonkeyPatch, word: str, may: bool) -> None:
    monkeypatch.setitem(live_run._STATE, "extended_glob", False)
    assert live_run._may_be_option(word) is may
