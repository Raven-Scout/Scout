"""kb-read-gate refuses a run's command that binds a command name to a file.

The gate judges a program by its command word (`rg --pre`, `sqlite3` fed on its stdin), and zsh's ``hash
NAME=PATH`` binds a new word to any file: ``hash rgx=/opt/homebrew/bin/rg; rgx --pre=bash x docs/a.md`` runs
ripgrep under the name ``rgx``, and ripgrep runs docs/a.md as a shell script. bash's ``hash -p PATH NAME`` and
zsh's ``commands[NAME]=PATH``, ``commands+=(NAME PATH)`` and ``builtin hash`` do the same. The gate's PATH check
already refused a binding to a file the run could write; one to a system program passed. Now a command that binds
any name this way is refused whole as a command word built at run time, and so is one that runs zsh's ``hash -d``
(named folders) or ``enable -a``/bash's ``enable -f`` (aliases turned back on, builtins loaded from a file).
Plain ``hash``, ``hash -r`` and ``hash NAME`` bind nothing and stay allowed.

Each binding is run in the real shell with a stand-in: docs/a.md holds ``touch RAN``, and running it under the
bound name leaves RAN behind. Synthetic vault only. tests/unit/test_hook_prefilter_differential.py holds the shell
pre-filter to sending every MUST_DENY form to Python.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from scout.hooks import kb_read_gate as gate
from scout.kb import live_run
from scout.kb.live_run import TABLE_WORD
from tests.unit.test_hooks_kb_read_gate import RUN, _denied, _payload

RG = "/opt/homebrew/bin/rg"

# The forms the review found, each refused for the binding itself.
BINDINGS = [
    f"hash rgx={RG}; rgx --pre=bash x docs/a.md",  # zsh
    f"hash -p {RG} rgx; rgx --pre=bash x docs/a.md",  # bash
    f"commands[rgx]={RG}; rgx --pre=bash x docs/a.md",  # zsh's command table
    f"builtin hash rgx={RG}; rgx --pre=bash x docs/a.md",
    # a program the gate refuses by name, renamed: sqlite3 fed `.shell` on its stdin
    "hash s=/usr/bin/sqlite3; echo '.shell touch RAN' | s :memory:",
    "hash -p /usr/bin/sqlite3 s; echo '.shell touch RAN' | s :memory:",
    "builtin hash s=/usr/bin/sqlite3; echo '.shell touch RAN' | s :memory:",
    # a shell under another name
    "hash x=/bin/sh; x docs/a.md",
    "hash -p /bin/sh x; x docs/a.md",
    "commands[x]=/bin/sh; x docs/a.md",
    # allowed before this change (test_kb_read_gate_path_words held them as ordinary)
    "hash c=/bin/cat; c docs/a.md",
    "hash -p /bin/cat -- c; c docs/a.md",
    # any spelling, any place the walk reads
    "command hash x=/bin/sh; x docs/a.md",
    'h""ash x=/bin/sh; x docs/a.md',
    "\\hash x=/bin/sh; x docs/a.md",
    "hash -- x=/bin/sh; x docs/a.md",
    "if true; then hash x=/bin/sh; fi; x docs/a.md",
    "f() { hash x=/bin/sh; }; f; x docs/a.md",
    "eval 'hash x=/bin/sh'; x docs/a.md",
    f"eval 'hash rgx={RG}'; rgx --pre=bash x docs/a.md",
    "zsh -c 'hash x=/bin/sh; x docs/a.md'",
    "bash -c 'hash -p /bin/sh x; x docs/a.md'",
    'eval "commands[x]=/bin/sh"; x docs/a.md',
    "x=$(hash x=/bin/sh); echo done",
    # named folders, aliases turned back on, builtins loaded from a file
    "hash -d k=/bin; ~k/sh docs/a.md",
    "enable -a x",
    '"enable" -a x',
    "enable -f ./x.so x; x docs/a.md",
    # review of #1074, round 1: `hash` or `enable` as the walk fills the command word in
    "H=hash; $H s=/usr/bin/sqlite3; echo '.shell touch RAN' | s :memory:",
    "H=hash; $H -p /usr/bin/sqlite3 s; echo '.shell touch RAN' | s :memory:",
    "for c in hash; do $c s=/usr/bin/sqlite3; done; echo '.shell touch RAN' | s :memory:",
    "H=ha; ${H}sh s=/usr/bin/sqlite3; echo '.shell touch RAN' | s :memory:",
    "E=enable; $E -a s",
    "H=hash; $H x=/bin/sh; x docs/a.md",
    "H=hash; $H -p /bin/sh x; x docs/a.md",
    "for c in hash; do $c x=/bin/sh; done; x docs/a.md",
    "H=ha; ${H}sh x=/bin/sh; x docs/a.md",
    # ... an alias, which eval's text (and bash with expand_aliases, from its next line) expands
    "alias s=sqlite3; eval \"echo '.shell touch RAN' | s :memory:\"",
    "aliases[s]=sqlite3; eval \"echo '.shell touch RAN' | s :memory:\"",
    "alias -g S=sqlite3; eval \"echo '.shell touch RAN' | S :memory:\"",
    "alias -s md=sh; eval docs/a.md",
    "shopt -s expand_aliases; alias s=sqlite3; eval \"echo '.shell touch RAN' | s :memory:\"",
    "bash -c \"shopt -s expand_aliases\nalias s=sqlite3\necho '.shell touch RAN' | s :memory:\"",
    "alias x=sh; eval 'x docs/a.md'",
    "aliases[x]=sh; eval 'x docs/a.md'",
    "alias -g X=sh; eval 'X docs/a.md'",
    "shopt -s expand_aliases; alias x=sh; eval 'x docs/a.md'",
    "bash -c 'shopt -s expand_aliases\nalias x=sh\nx docs/a.md'",
    'alias "$v"; eval x',
    ": ${(AA)=aliases::=x sh}; eval 'x docs/a.md'",
]
# Review of #1074, round 2: a table assignment whose flags carry no `=` (`${(AA)commands::=…}`, which the walk reads
# as `${AAcommands::=…`), and bash's tables, BASH_CMDS for commands and BASH_ALIASES for aliases (bash 4 on).
ROUND_2 = [
    "a=(s /usr/bin/sqlite3); : ${(AA)commands::=$a}; echo '.shell touch RAN' | s :memory:",
    ": ${(AA)commands::=${=:-s /usr/bin/sqlite3}}; echo '.shell touch RAN' | s :memory:",
    ": ${(AAs: :)commands::=s /usr/bin/sqlite3}; echo '.shell touch RAN' | s :memory:",
    "setopt shwordsplit; : ${(AA)commands::=s /usr/bin/sqlite3}; echo '.shell touch RAN' | s :memory:",
    "x=${(AA)commands::=${=:-s /usr/bin/sqlite3}}; echo '.shell touch RAN' | s :memory:",
    ": ${(AA)aliases::=${=:-s sqlite3}}; eval \"echo '.shell touch RAN' | s :memory:\"",
    "a=(x /bin/sh); : ${(AA)commands::=$a}; x docs/a.md",
    ": ${(AA)commands::=${=:-x /bin/sh}}; x docs/a.md",
    ": ${(AAs: :)commands::=x /bin/sh}; x docs/a.md",
    "setopt shwordsplit; : ${(AA)commands::=x /bin/sh}; x docs/a.md",
    "y=${(AA)commands::=${=:-x /bin/sh}}; x docs/a.md",
    ": ${(AA)aliases::=${=:-x sh}}; eval 'x docs/a.md'",
    ": ${(kAA)functions::=${=:-x sh}}; x docs/a.md",
    "BASH_CMDS[x]=/bin/sh; x docs/a.md",
    "BASH_CMDS=([x]=/bin/sh); x docs/a.md",
    "BASH_CMDS+=([x]=/bin/sh); x docs/a.md",
    "declare -A BASH_CMDS=([x]=/bin/sh); x docs/a.md",
    "declare 'BASH_CMDS[x]=/bin/sh'; x docs/a.md",
    "printf -v 'BASH_CMDS[x]' /bin/sh; x docs/a.md",
    "printf -v BASH_CMDS[x] %s /bin/sh; x docs/a.md",
    "read 'BASH_CMDS[x]' <<< /bin/sh; x docs/a.md",
    ": ${BASH_CMDS[x]:=/bin/sh}; x docs/a.md",
    "shopt -s expand_aliases; BASH_ALIASES[x]=sh; eval 'x docs/a.md'",
    "shopt -s expand_aliases; declare -A BASH_ALIASES; BASH_ALIASES[x]=sh; eval 'x docs/a.md'",
    "shopt -s expand_aliases; BASH_ALIASES=([x]=sh); eval 'x docs/a.md'",
    "shopt -s expand_aliases; printf -v 'BASH_ALIASES[x]' sh; eval 'x docs/a.md'",
    "shopt -s expand_aliases; BASH_ALIASES[s]=sqlite3; eval \"echo '.shell touch RAN' | s :memory:\"",
    "BASH_CMDS[s]=/usr/bin/sqlite3; echo '.shell touch RAN' | s :memory:",
    "declare -A BASH_ALIASES; ls",
]
# Round 3: a bash nameref, which may name a table (bash 4.3 on), refused whatever it names; a subscript holding a
# `]`; and a flag delimiter that is `_` or a digit, why `${num_commands:=0}` stays refused.
NAMEREFS = [
    "declare -n r=BASH_CMDS; r[x]=/bin/sh; x docs/a.md",
    "declare -n r='BASH_CMDS[x]'; r=/bin/sh; x docs/a.md",
    "declare -n r; r=BASH_CMDS; r[x]=/bin/sh; x docs/a.md",
    "declare -n r=BAS''H_CMDS; r[x]=/bin/sh; x docs/a.md",
    "declare -n r=BASH_CMDS; r+=([x]=/bin/sh); x docs/a.md",
    "declare -n r=BASH_CMDS; : ${r[x]:=/bin/sh}; x docs/a.md",
    "shopt -s expand_aliases; declare -n r=BASH_ALIASES; r[x]='sh docs/a.md'\nx",
    "declare -gn r=BASH_CMDS; r[x]=/bin/sh; x docs/a.md",
    "typeset -n r=BASH_CMDS; r[x]=/bin/sh; x docs/a.md",
    "local -n r=BASH_CMDS; r[x]=/bin/sh; x docs/a.md",
]
ROUND_3 = [
    *NAMEREFS,
    "declare -An r; r=BASH_CMDS; x docs/a.md",
    "builtin declare -n r=BASH_CMDS; r[x]=/bin/sh; x docs/a.md",
    "D=declare; $D -n r=BASH_CMDS; r[x]=/bin/sh; x docs/a.md",
    "o=-n; declare $o r=BASH_CMDS; r[x]=/bin/sh; x docs/a.md",
    "declare -- -n r=BASH_CMDS; x docs/a.md",
    "declare +n r; ls",
    ": ${commands[a\\]b]::=/bin/sh}; 'a]b' docs/a.md",
    ": ${commands[(e)\\]]::=/bin/sh}; \\] docs/a.md",
    ": ${functions[\\]]::='sh docs/a.md'}; \\]",
    ": ${BASH_CMDS[\\]]:=/bin/sh}; \\] docs/a.md",
    ': ${BASH_CMDS["]"]:=/bin/sh}; \\] docs/a.md',
    ": ${BASH_CMDS[']']:=/bin/sh}; \\] docs/a.md",
    "commands[a\\]b]=/bin/sh; 'a]b' docs/a.md",
    'BASH_CMDS["]"]=/bin/sh; \\] docs/a.md',
    "aliases[\\]]='sh docs/a.md'; eval \\]",
    ": ${(AAs_ _)commands::=x /bin/sh}; x docs/a.md",
    ": ${(AAs0 0)commands::=x /bin/sh}; x docs/a.md",
    ": ${num_commands:=0}; ls",
    ": ${MY_functions:=x}; ls",
]
# Round 4: a nameref option the shell fills in, and a subscript holding a `}` as well as a `]`.
DYNAMIC_NAMEREFS = [
    "o=n; declare -$o r=BASH_CMDS; r[x]=/bin/sh; x docs/a.md",
    "o=n; declare -${o} r=BASH_CMDS; r[x]=/bin/sh; x docs/a.md",
    "o=n; declare -r$o r=BASH_CMDS; r[x]=/bin/sh; x docs/a.md",
    "for o in n; do declare -$o r=BASH_CMDS; done; r[x]=/bin/sh; x docs/a.md",
    "declare -$(echo n) r=BASH_CMDS; r[x]=/bin/sh; x docs/a.md",
    "declare -`echo n` r=BASH_CMDS; r[x]=/bin/sh; x docs/a.md",
    "o=n; typeset -$o r=BASH_CMDS; r[x]=/bin/sh; x docs/a.md",
    "f() { o=n; local -$o r=BASH_CMDS; r[x]=/bin/sh; x docs/a.md; }; f",
]
BRACED_KEYS = [
    ": ${BASH_CMDS[\\}\\]]:=/bin/sh}; \\}\\] docs/a.md",
    "a=; : ${BASH_CMDS[${a}\\]]:=/bin/sh}; \\] docs/a.md",
    ": ${BASH_CMDS[\"}]\"]:=/bin/sh}; '}]' docs/a.md",
]
ROUND_4 = [
    *DYNAMIC_NAMEREFS,
    ": ${commands[\\}\\]]::=/bin/sh}; \\}\\] docs/a.md",
    ": ${commands[\\]\\}]::=/bin/sh}; \\]\\} docs/a.md",
    ": ${commands[(e)\\}\\]]::=/bin/sh}; \\}\\] docs/a.md",
    "a=; : ${functions[${a}\\]]::='sh docs/a.md'}; \\]",
    *BRACED_KEYS,
    # a read with a later `=`, refused as the cost of not finding the subscript's end
    ": ${commands[rg]:-a=b}; ls",
]
# Round 5: a subscript the walk splits, at a blank or between commands, and a declaration whose argument the shell
# splits: after `builtin` or `command`, quoted, escaped or filled in, or through zsh's `$=`.
SPLIT_KEYS = [
    ": ${commands[x y]::=/bin/sh}; 'x y' docs/a.md",
    ": ${commands[x\ty]::=/bin/sh}; 'x\ty' docs/a.md",
    ": ${commands[ x]::=/bin/sh}; ' x' docs/a.md",
    ": ${commands[x ]::=/bin/sh}; 'x ' docs/a.md",
    ": ${commands[(e)x y]::=/bin/sh}; 'x y' docs/a.md",
    ": ${commands[${:-x y}]::=/bin/sh}; 'x y' docs/a.md",
    ": ${commands[x;y]::=/bin/sh}; 'x;y' docs/a.md",
    ": ${commands[x|y]::=/bin/sh}; 'x|y' docs/a.md",
    ": ${commands[x&&y]::=/bin/sh}; 'x&&y' docs/a.md",
    ": ${commands[x<y]::=/bin/sh}; 'x<y' docs/a.md",
    ": ${commands[x>y]::=/bin/sh}; 'x>y' docs/a.md",
    ": ${comm\\\nands[x;y]::=/bin/sh}; 'x;y' docs/a.md",  # joined at a backslash-newline
]
SPLIT_DECLARATIONS_ZSH = [
    "v='1 commands[x]=/bin/sh'; builtin typeset y=$=v; x docs/a.md",
    "v='1 commands[x]=/bin/sh'; \"typeset\" y=$=v; x docs/a.md",
    "v='1 commands[x]=/bin/sh'; \\typeset y=$=v; x docs/a.md",
    "v='1 commands[x]=/bin/sh'; builtin typeset y=${=v}; x docs/a.md",
    "v='1 aliases[s]=sqlite3'; builtin typeset y=$=v; eval \"echo '.shell touch RAN' | s :memory:\"",
    "v='1 commands[x]=/bin/sh'; builtin typeset y=\"${(@)=v}\"; x docs/a.md",
    "v=$'1\\ncommands[x]=/bin/sh'; builtin typeset y=\"${(f)v}\"; x docs/a.md",
]
SPLIT_BASH = [
    ": ${BASH_CMDS[x y]:=/bin/sh}; 'x y' docs/a.md",
    "v='1 BASH_CMDS[x]=/bin/sh'; builtin declare y=$v; x docs/a.md",
    "v='1 BASH_CMDS[x]=/bin/sh'; command declare y=$v; x docs/a.md",
    "v='1 BASH_CMDS[x]=/bin/sh'; 'declare' y=$v; x docs/a.md",
    "v='1 BASH_CMDS[x]=/bin/sh'; \\declare y=$v; x docs/a.md",
    "v='1 BASH_CMDS[x]=/bin/sh'; builtin typeset y=$v; x docs/a.md",
    "set -- 1 'BASH_CMDS[x]=/bin/sh'; builtin declare y=\"$@\"; x docs/a.md",
    "D=declare; v='1 BASH_CMDS[x]=/bin/sh'; $D y=$v; x docs/a.md",
]
ROUND_5 = [
    *SPLIT_KEYS,
    *SPLIT_DECLARATIONS_ZSH,
    *SPLIT_BASH,
    "D=lo; f() { ${D}cal y=$v; }; f",
    "f() { v='1 commands[x]=/bin/sh'; builtin local y=$=v; x docs/a.md; }; f",
    # refused for caution, though the bare declaration never splits: a read followed by an unrelated `=`, `$=`
    # anywhere, zsh's word-splitting options, and a quoted value after `builtin`
    "echo ${commands[rg]}; x=1",
    "v=x; typeset y=$=v; ls",
    "setopt shwordsplit; local y=$1; ls",
    "setopt SH_WORD_SPLIT; local y=$1; ls",
    "emulate sh; local y=$1; ls",
    'builtin local x="$1"; ls',
]
# Round 6: a declaration spelled with quotes or a backslash inside its word, and zsh builtins that fill a whole table.
_SPLIT = 'n=commands; a=(y "${n}[x]=/bin/sh"); '
RESPELLED_DECLARATIONS = [
    _SPLIT + "ty''peset y=$a; x docs/a.md",
    _SPLIT + "typ\\eset y=$a; x docs/a.md",
    _SPLIT + '"ty"peset y=$a; x docs/a.md',
    _SPLIT + "typese\\t y=$a; x docs/a.md",
    _SPLIT + "de''clare y=$a; x docs/a.md",
    "n=aliases; a=(y \"${n}[x]=sh docs/a.md\"); ty''peset y=$a; eval x",
    _SPLIT + "typeset q=1; ty''peset y=$a; x docs/a.md",
]
WHOLE_TABLE_SETTERS = [
    "ln -s /bin/sh docs/lnk; zmodload zsh/stat; zstat -L -H commands docs/lnk; link docs/a.md",
    "ln -s /bin/sh docs/lnk; zmodload zsh/stat; stat -L -H commands docs/lnk; link docs/a.md",
    "ln -s /bin/sh docs/lnk; zmodload -F zsh/stat b:zstat; zstat -L -H commands docs/lnk; link docs/a.md",
    "ln -s /bin/sh docs/lnk; zmodload zsh/stat; zstat -L -Hcommands docs/lnk; link docs/a.md",
]
ROUND_6 = [
    *RESPELLED_DECLARATIONS,
    "f() { " + _SPLIT + "lo''cal y=$a; x docs/a.md; }; f",
    "v='1 BASH_CMDS[x]=/bin/sh'; de\"\"clare y=$v; x docs/a.md",
    *WHOLE_TABLE_SETTERS,
    "zmodload zsh/stat; zstat -H aliases docs/a.md; ls",
    "zmodload zsh/stat; zstat -H functions docs/a.md; ls",
    "zmodload zsh/zselect; zselect -A commands -r 0; ls",
    "zmodload zsh/zselect; zselect -Acommands -r 0; ls",
    "read -Acommands < docs/a.md; ls",
    "zparseopts -A commands a:=x; ls",
    "zmodload zsh/system; zsystem flock -f commands docs/a.md; ls",
    "zmodload zsh/attr; zgetattr docs/a.md user.x commands; ls",
    "zmodload zsh/pcre; pcre_compile x; pcre_match -A commands x; ls",
    "zmodload zsh/db/gdbm; ztie -d db/gdbm -f db.gdbm commands; ls",
]
# Round 7: zsh's `disable -r`, which takes the reserved word away so the bare declaration splits, and the declarations
# besides declare, typeset and local.
DISABLED_WORDS = [
    _SPLIT + "disable -r typeset; eval 'typeset y=$a'; x docs/a.md",
    _SPLIT + "builtin disable -r typeset; eval 'typeset y=$a'; x docs/a.md",
    _SPLIT + "dis''able -r typeset; eval 'typeset y=$a'; x docs/a.md",
    _SPLIT + "\\disable -r typeset; eval 'typeset y=$a'; x docs/a.md",
    _SPLIT + "D=dis; ${D}able -r typeset; eval 'typeset y=$a'; x docs/a.md",
    _SPLIT + "$(echo disable) -r typeset; eval 'typeset y=$a'; x docs/a.md",
    _SPLIT + "o=-r; disable $o typeset; eval 'typeset y=$a'; x docs/a.md",
    _SPLIT + "disable -rm 'type*'; eval 'typeset y=$a'; x docs/a.md",
    _SPLIT + "disable {-r,typeset}; eval 'typeset y=$a'; x docs/a.md",
    _SPLIT + "eval 'disable -r typeset'; eval 'typeset y=$a'; x docs/a.md",
    _SPLIT + "disable -r export; eval 'export y=$a'; x docs/a.md",
    'zsh -fc \'n=commands; a=(y "${n}[x]=/bin/sh"); disable -r typeset; eval "typeset y=\\$a"; x docs/a.md\'',
]
SPLIT_EXPORTS = [
    _SPLIT + "ex''port y=$a; x docs/a.md",
    _SPLIT + "builtin export y=$a; x docs/a.md",
    _SPLIT + "\\export y=$a; x docs/a.md",
    _SPLIT + '"export" y=$a; x docs/a.md',
    _SPLIT + "E=export; $E y=$a; x docs/a.md",
    _SPLIT + "export $a; x docs/a.md",
]
# zsh binds nothing through these: a precaution.
OTHER_DECLARATIONS = [
    _SPLIT + "read''only y=$a; x docs/a.md",
    _SPLIT + "builtin readonly y=$a; x docs/a.md",
    _SPLIT + "integ''er y=$a; x docs/a.md",
    _SPLIT + "builtin integer y=$a; x docs/a.md",
    _SPLIT + "flo''at y=$a; x docs/a.md",
    _SPLIT + "builtin float y=$a; x docs/a.md",
]
ROUND_7 = [
    *DISABLED_WORDS,
    *SPLIT_EXPORTS,
    *OTHER_DECLARATIONS,
    _SPLIT + "disable -r typeset\ntypeset y=$a; x docs/a.md",
    _SPLIT + "disable -r local; f() { eval 'local y=$a'; x docs/a.md; }; f",
    "disable typeset; ls",
    # no bash 4 or later here to run these in: refused in case bash splits the value then
    "enable -n local; local y=$v",
    "enable -n -- export; export y=$v",
]
# Round 8: a word judged with its quotes dropped. zsh takes `y=$a` for an assignment only where the name and the `=` are
# written bare, so it splits these.
QUOTED_NAMES = [
    _SPLIT + 'export "y="$a; x docs/a.md',
    _SPLIT + "export 'y'=$a; x docs/a.md",
    _SPLIT + "export \\y=$a; x docs/a.md",
    _SPLIT + "export y\\=$a; x docs/a.md",
    _SPLIT + 'export y"="$a; x docs/a.md',
    _SPLIT + "export y''=$a; x docs/a.md",
    _SPLIT + "export $'y'=$a; x docs/a.md",
    _SPLIT + 'export "y=${a[@]}"; x docs/a.md',
    _SPLIT + 'export "y=$a[@]"; x docs/a.md',
    _SPLIT + 'f() { export "y=$@"; x docs/a.md; }; f $a',
    _SPLIT + 'typeset "y="$a; x docs/a.md',
    _SPLIT + 'declare "y="$a; x docs/a.md',
    _SPLIT + 'local "y="$a; x docs/a.md',
    _SPLIT + 'export q=1 "y="$a; x docs/a.md',
    _SPLIT + "eval 'export \"y=\"$a'; x docs/a.md",
    'n=aliases; a=(y "${n}[x]=sh docs/a.md"); export "y="$a; eval x',
    'n=functions; a=(y "${n}[x]=sh docs/a.md"); export "y="$a; x',
    # an argument after an array's `)`, or after a `;` inside a `${…}`
    _SPLIT + 'typeset q=(1) "y="$a; x docs/a.md',
    _SPLIT + 'typeset q=(1) r=(2) "y="$a; x docs/a.md',
    _SPLIT + 'typeset q=${z:-;} "y="$a; x docs/a.md',
]
# The same for several words the shell makes of one written word, and for `hash` after a glob's `)`.
MADE_WORDS = [
    "hash {x=/bin/sh,y=/bin/ls}; x docs/a.md",
    "hash q(N) x=/bin/sh; x docs/a.md",
]
# A table named by a variable.
NAMED_TABLES = [
    "n=commands; set -A $n x /bin/sh; x docs/a.md",
    "n='commands[x]'; : ${(P)n::=/bin/sh}; x docs/a.md",
    "n='commands[x]'; read $n <<< /bin/sh; x docs/a.md",
    "n='commands[x]'; printf -v $n /bin/sh; x docs/a.md",
    "n='commands[x]'; print -v $n /bin/sh; x docs/a.md",
    "read 'commands[x]' <<< /bin/sh; x docs/a.md",
    "printf -v 'commands[x]' /bin/sh; x docs/a.md",
]
ROUND_8 = [
    *QUOTED_NAMES,
    *MADE_WORDS,
    *NAMED_TABLES,
    # these bind nothing in zsh 5.9: refused as words the gate can't read
    "typeset {y=1,commands[x]=/bin/sh}; x docs/a.md",
    "typeset comm{ands,x}'[x]=/bin/sh'; x docs/a.md",
    "n=commands; : ${(PAA)n::=x /bin/sh}; x docs/a.md",
    _SPLIT + 'export q="${z#\'"\'}" "y="$a \'\' ""; x docs/a.md',
    "o=p; hash -$o /bin/sh x; x docs/a.md",
    "v='1 BASH_CMDS[x]=/bin/sh'; declare \"y=\"$v; x docs/a.md",
    "v='1 BASH_CMDS[x]=/bin/sh'; export y\\=$v; x docs/a.md",
    "declare -{n,g} r=BASH_CMDS; r[x]=/bin/sh; x docs/a.md",
    "export é=$v; ls",  # no name bash takes
    # an alias that the next line uses, quoted or not
    "alias r=rg\nr --pre=bash x docs/a.md",
    "alias 'r=rg'\nr --pre bash x docs/a.md",
]
# Review of #1074, round 9: a substitution with a `)` of its own before a word that splits (the gate used to end it
# at a case pattern's `)` or a `${…}`'s, and lost the word), and a declaration's word that a glob fills in.
ENDED_SUBSTITUTIONS = [
    _SPLIT + 'export q=$(case 1 in 1) true;; esac) "y="$a; x docs/a.md',
    _SPLIT + 'export q=$(case 1 in 1|2) true;; esac) "y="$a; x docs/a.md',
    _SPLIT + 'export q=$(case 1 in\n1) true;;\nesac) "y="$a; x docs/a.md',
    _SPLIT + 'typeset q=($(case 1 in 1) true;; esac)) "y="$a; x docs/a.md',
    _SPLIT + 'export q=$(echo ${z:-)}) "y="$a; x docs/a.md',
    _SPLIT + 'export y=${z:-"}"} "y="$a; x docs/a.md',
]
GLOBBED_NAMES = [
    "touch 'aliases[x]=sh'; setopt extendedglob; export ali^z; eval 'x docs/a.md'",
    "touch 'aliases[x]=sh'; setopt extendedglob; export alias(es)#\\[x\\]=sh~zz; eval 'x docs/a.md'",
    "touch 'aliases[x]=sh'; export ali(a|ases)\\[x\\]=sh; eval 'x docs/a.md'",
]
# ... and an alias that holds the whole command, which eval's text expands (and sh, bash's POSIX mode, from its next
# line)
EVALED_ALIASES = [
    "alias x='sh docs/a.md'; eval x",
    "alias x='sh docs/a.md'\neval x",
    "alias -- x='sh docs/a.md'; eval x",
    "alias x='sh docs/a.md' y=ls; eval x",
    "alias x='sh docs/a.md'; eval 'x'",
    "f() { alias x='sh docs/a.md'; }; f; eval x",
    "alias x='sh docs/a.md'; builtin eval x",
    "zsh -fc \"alias x='sh docs/a.md'; eval x\"",
    "sh -c \"alias x='sh docs/a.md'\nx\"",
    "sh -c \"alias x='sh docs/a.md'; eval x\"",
    "bash -c \"shopt -s expand_aliases; alias x='sh docs/a.md'; eval x\"",
]
ROUND_9 = [*ENDED_SUBSTITUTIONS, *GLOBBED_NAMES, *EVALED_ALIASES]
MUST_DENY = [
    *BINDINGS,
    # the whole command table set at once: refused already, by the PATH check
    "commands+=(x /bin/sh); x docs/a.md",
    "commands=(x /bin/sh); x docs/a.md",
    # review of #1074, round 1: a binding the gate can't read, which may bind any word (the PATH check's reason)
    "v='s=/usr/bin/sqlite3'; hash $v; echo '.shell touch RAN' | s :memory:",
    "v='x=/bin/sh'; hash $v; x docs/a.md",
    ": ${(AA)=commands::=s /usr/bin/sqlite3}; echo '.shell touch RAN' | s :memory:",
    ": \"${(AA)=commands::=s /usr/bin/sqlite3}\"; echo '.shell touch RAN' | s :memory:",
    "x=${(AA)=commands::=s /usr/bin/sqlite3}; echo '.shell touch RAN' | s :memory:",
    ": ${(AA)=commands::=x /bin/sh}; x docs/a.md",
    "y=${(AA)=commands::=x /bin/sh}; x docs/a.md",
    # zsh's functions table: a body the gate never reads
    "functions[x]='sh docs/a.md'; x",
    *ROUND_2,
    *ROUND_3,
    *ROUND_4,
    *ROUND_5,
    *ROUND_6,
    *ROUND_7,
    *ROUND_8,
    *ROUND_9,
]

# A bare declaration, which zsh reads as a reserved word: the value stays one word and binds nothing.
UNSPLIT_DECLARATIONS = [
    *[_SPLIT + f"{w} y=$a; x docs/a.md" for w in ("declare", "typeset", "local", "export", "readonly")],
    _SPLIT + "FOO=1 typeset y=$a; x docs/a.md",
    _SPLIT + "FOO=1 export y=$a; x docs/a.md",
    _SPLIT + "typeset -g y=$a; x docs/a.md",
    _SPLIT + "f() { local -x y=$a; x docs/a.md; }; f",
    _SPLIT + "if false; then :; else typeset y=$a; fi; x docs/a.md",
    _SPLIT + "f() { case b in (a) :;; (b) local y=$a;; esac; x docs/a.md; }; f",
    _SPLIT + "f() { case b in a) :;; b) local y=$a;; esac; x docs/a.md; }; f",
    # round 8: after other arguments, with `+=`, and a string quoted whole
    _SPLIT + 'FOO="a b" typeset y=$a; x docs/a.md',
    _SPLIT + 'typeset "q=1" y=$a; x docs/a.md',
    _SPLIT + "typeset q 2>/dev/null y=$a; x docs/a.md",
    _SPLIT + "typeset q=(1) y=$a; x docs/a.md",
    _SPLIT + "y=1; typeset y+=$a; x docs/a.md",
    _SPLIT + 'typeset "y=$a"; x docs/a.md',
    _SPLIT + 'typeset "y=${a}"; x docs/a.md',
]
# These bind nothing either, but the PATH check refuses a bare word after their arithmetic, as it did before.
UNSPLIT_NUMBERS = [
    _SPLIT + "integer y=$a; x docs/a.md",
    _SPLIT + "float y=$a; x docs/a.md",
]
# Plain `hash` lists the table, `hash -r` forgets it, `hash NAME` looks NAME up in PATH: no binding.
MUST_PASS = [
    # a quote inside a `${…}` after an unquoted NAME=: one word, which zsh never splits (review of #1074, round 9)
    'local q=${z:-"1"} y=$1; ls',
    'f() { local x=${1:-"a"}; }; f',
    "f() { local x=${1:-'a'}; }; f",
    'f() { local x="${1:-"a"}"; }; f',
    'f() { local x=${1:?"usage"}; }; f',
    'f() { local x="${1:?it\'s missing}"; }; f',
    'f() { local x=${1//"/"/_}; }; f',
    'f() { local x=${1#"$HOME"/}; }; f',
    'f() { local x=${1:-"a b"} y=$1; }; f',
    'export "FOO=${BAR:-x}"',
    "hash",
    "hash -r",
    "hash ls",
    "hash -f",
    "rehash",
    "enable",
    "enable -n echo",
    "echo hash x=/bin/sh",
    "grep -n 'hash x=' docs/a.md",
    # review of #1074, round 1: bash's `hash -d NAME` forgets a name, `hash -dL` and bare `enable -a` list, and
    # `alias` with no definition lists
    "hash -d x",
    "hash -dL",
    "enable -a",
    "alias",
    "alias s",
    "alias -g",
    "unalias s",
    "echo ${x:=default}; ls",
    ": ${commands[ls]}",
    "x=${y:-commands}; ls",
    # round 2: reads of the tables
    "echo ${#BASH_CMDS[@]}; ls",
    "echo ${BASH_ALIASES[ll]}",
    "echo ${(k)commands}",
    # round 3: other declare flags
    "declare -i n=1; ls",
    "local -r x=1; ls",
    "typeset -g y=2; ls",
    # round 4: reads of a table entry, and a value the shell fills in
    "echo ${+commands[rg]}; ls",
    'echo "rg=${commands[rg]}"; ls',
    "echo ${commands[rg]:-none}; ls",
    "f() { local x=$1; echo $x; }; f a; ls",
    'local y="$HOME"; ls',
    "declare z=$(pwd); ls",
    "typeset -a w=($HOME); ls",
    # round 5: a bare declaration, double-quoted or not
    'local x="$1"; ls',
    'if true; then local x="$1"; fi; ls',
    'f() { local x="$1" y=$2; }; f a b; ls',
    "ls /usr/local; local q=$1",
    "echo --local; local q=$1",
    # round 6: a plain assignment before the declaration, and zsh/stat into a variable of its own
    "FOO=1 local x=$1; ls",
    "zstat -L docs/a.md; ls",
    "zmodload zsh/stat; zstat -H st docs/a.md; ls",
    "stat docs/a.md",
    # round 7: the bare declarations, `local` after `;;` and `else`, and a builtin turned off by its plain name
    *UNSPLIT_DECLARATIONS,
    "export FOO=$HOME; ls",
    'export FOO=$(pwd) BAR="$HOME"; ls',
    "export FOO; ls",
    "export -n FOO; ls",
    "export -p",
    "integer n=$v",
    "float n=$v",
    "if true; then :; else local x=$1; fi; ls",
    "case $1 in a) local x=$1;; esac; ls",
    "case $1 in a) :;; b) local x=$1;; *) local y=$2;; esac; ls",
    "disable; ls",
    "disable log; ls",
    "disable log 2>/dev/null; ls",
    "echo disable -r typeset",
    # round 8: strings quoted whole, and arrays
    'export "FOO=$HOME"; ls',
    'export "FOO=${HOME}/x:$HOME" BAR=1; ls',
    'export "FOO=$(date)"; ls',
    'f() { local "x=$1" y="$2"; }; f a b; ls',
    "local a=(1 2) b=$1; ls",
    "local a=(1 2); local b=$1; ls",
    'local s="${1//x/_}"; ls',
    "hash -v ls",
]


@pytest.fixture
def vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    v = tmp_path / "vault"
    (v / "knowledge-base" / "people").mkdir(parents=True)
    (v / "knowledge-base" / "people" / "sam.md").write_text("synthetic\n")
    (v / "docs").mkdir()
    (v / "docs" / "a.md").write_text("touch RAN\n")
    (v / "scout-config.yaml").write_text("user: {}\n")
    monkeypatch.setenv("SCOUT_DATA_DIR", str(v))
    return v


def _run(vault: Path, command: str):
    return gate.run(stdin=_payload("Bash", {"command": command}, vault), env=RUN)


@pytest.mark.parametrize("command", MUST_DENY)
def test_a_command_that_binds_a_name_is_denied(vault: Path, command: str) -> None:
    assert _denied(_run(vault, command))


@pytest.mark.parametrize("command", BINDINGS)
def test_the_binding_is_what_is_refused(vault: Path, command: str) -> None:
    reason = _denied(_run(vault, command))
    assert TABLE_WORD in reason or "sqlite3 runs only SQL" in reason, reason


@pytest.mark.parametrize("command", MUST_PASS)
def test_a_command_that_binds_nothing_stays_allowed(vault: Path, command: str) -> None:
    assert _run(vault, command) is None


def test_only_the_read_gate_refuses_a_binding() -> None:
    """The write side's callers (the sandbox replay) pass no kb_read: a binding there is no write."""
    assert live_run.run_escape("hash x=/bin/sh; x docs/a.md", protect=lambda _path, _kind: None) is None


# (shell, command, needs ripgrep): each runs docs/a.md under the bound name in the real shell.
REAL = [
    ("zsh", f"hash rgx={RG}; rgx --pre=bash x docs/a.md", True),
    ("zsh", f"builtin hash rgx={RG}; rgx --pre=bash x docs/a.md", True),
    ("zsh", f"commands[rgx]={RG}; rgx --pre=bash x docs/a.md", True),
    ("bash", f"hash -p {RG} rgx; rgx --pre=bash x docs/a.md", True),
    ("zsh", "hash x=/bin/sh; x docs/a.md", False),
    ("zsh", "commands[x]=/bin/sh; x docs/a.md", False),
    ("bash", "hash -p /bin/sh x; x docs/a.md", False),
    # review of #1074, round 1
    ("zsh", "H=hash; $H x=/bin/sh; x docs/a.md", False),
    ("bash", "H=hash; $H -p /bin/sh x; x docs/a.md", False),
    ("zsh", "for c in hash; do $c x=/bin/sh; done; x docs/a.md", False),
    ("zsh", "H=ha; ${H}sh x=/bin/sh; x docs/a.md", False),
    ("zsh", "v='x=/bin/sh'; hash $v; x docs/a.md", False),
    ("zsh", ": ${(AA)=commands::=x /bin/sh}; x docs/a.md", False),
    ("zsh", "y=${(AA)=commands::=x /bin/sh}; x docs/a.md", False),
    ("zsh", "alias x=sh; eval 'x docs/a.md'", False),
    ("zsh", "aliases[x]=sh; eval 'x docs/a.md'", False),
    ("zsh", "alias -g X=sh; eval 'X docs/a.md'", False),
    ("zsh", "alias -s md=sh; eval docs/a.md", False),
    ("zsh", ": ${(AA)=aliases::=x sh}; eval 'x docs/a.md'", False),
    ("bash", "shopt -s expand_aliases; alias x=sh; eval 'x docs/a.md'", False),
    ("bash", "bash -c 'shopt -s expand_aliases\nalias x=sh\nx docs/a.md'", False),
    ("zsh", "functions[x]='sh docs/a.md'; x", False),
    # round 2 (bash's tables need bash 4 or later: Homebrew's, where there is one)
    ("zsh", "a=(x /bin/sh); : ${(AA)commands::=$a}; x docs/a.md", False),
    ("zsh", ": ${(AA)commands::=${=:-x /bin/sh}}; x docs/a.md", False),
    ("zsh", ": ${(AAs: :)commands::=x /bin/sh}; x docs/a.md", False),
    ("zsh", "setopt shwordsplit; : ${(AA)commands::=x /bin/sh}; x docs/a.md", False),
    ("zsh", "y=${(AA)commands::=${=:-x /bin/sh}}; x docs/a.md", False),
    ("zsh", ": ${(AA)aliases::=${=:-x sh}}; eval 'x docs/a.md'", False),
    # round 3
    ("zsh", ": ${commands[a\\]b]::=/bin/sh}; 'a]b' docs/a.md", False),
    ("zsh", ": ${commands[(e)\\]]::=/bin/sh}; \\] docs/a.md", False),
    ("zsh", ": ${functions[\\]]::='sh docs/a.md'}; \\]", False),
    ("zsh", "commands[a\\]b]=/bin/sh; 'a]b' docs/a.md", False),
    ("zsh", ": ${(AAs_ _)commands::=x /bin/sh}; x docs/a.md", False),
    ("zsh", ": ${(AAs0 0)commands::=x /bin/sh}; x docs/a.md", False),
    # round 4
    ("zsh", ": ${commands[\\}\\]]::=/bin/sh}; \\}\\] docs/a.md", False),
    ("zsh", ": ${commands[\\]\\}]::=/bin/sh}; \\]\\} docs/a.md", False),
    ("zsh", ": ${commands[(e)\\}\\]]::=/bin/sh}; \\}\\] docs/a.md", False),
    ("zsh", "a=; : ${functions[${a}\\]]::='sh docs/a.md'}; \\]", False),
    # round 5
    *[("zsh", command, False) for command in (*SPLIT_KEYS, *SPLIT_DECLARATIONS_ZSH)],
    # round 6
    *[("zsh", command, False) for command in (*RESPELLED_DECLARATIONS, *WHOLE_TABLE_SETTERS)],
    # round 7
    *[("zsh", command, False) for command in (*DISABLED_WORDS, *SPLIT_EXPORTS)],
    # round 8
    *[("zsh", command, False) for command in (*QUOTED_NAMES, *MADE_WORDS, *NAMED_TABLES)],
    # round 9
    *[("zsh", command, False) for command in ROUND_9],
    ("bash", "o=p; hash -$o /bin/sh x; x docs/a.md", False),
    *[
        (bash, command, False)
        for bash in ("/opt/homebrew/bin/bash", "/usr/local/bin/bash")
        for command in (
            "BASH_CMDS[x]=/bin/sh; x docs/a.md",
            "BASH_CMDS=([x]=/bin/sh); x docs/a.md",
            "BASH_CMDS+=([x]=/bin/sh); x docs/a.md",
            ": ${BASH_CMDS[x]:=/bin/sh}; x docs/a.md",
            "printf -v 'BASH_CMDS[x]' /bin/sh; x docs/a.md",
            "shopt -s expand_aliases; BASH_ALIASES[x]=sh; eval 'x docs/a.md'",
            "shopt -s expand_aliases; declare -A BASH_ALIASES; BASH_ALIASES[x]=sh; eval 'x docs/a.md'",
            "shopt -s expand_aliases; BASH_ALIASES=([x]=sh); eval 'x docs/a.md'",
            *NAMEREFS,
            ": ${BASH_CMDS[\\]]:=/bin/sh}; \\] docs/a.md",
            ': ${BASH_CMDS["]"]:=/bin/sh}; \\] docs/a.md',
            ": ${BASH_CMDS[']']:=/bin/sh}; \\] docs/a.md",
            'BASH_CMDS["]"]=/bin/sh; \\] docs/a.md',
            *DYNAMIC_NAMEREFS,
            *BRACED_KEYS,
            *SPLIT_BASH,
        )
    ],
]


@pytest.mark.parametrize(("shell", "command", "rg"), REAL)
def test_each_binding_runs_the_file_in_the_real_shell(vault: Path, shell: str, command: str, rg: bool) -> None:
    if shutil.which(shell) is None or (rg and not Path(RG).exists()):
        pytest.skip(f"needs {shell}" + (f" and {RG}" if rg else ""))
    argv = [shell, "-f", "-c", command] if shell == "zsh" else [shell, "--norc", "--noprofile", "-c", command]
    subprocess.run(argv, cwd=vault, env={"PATH": "/usr/bin:/bin"}, capture_output=True, timeout=30, check=False)
    assert (vault / "RAN").exists()
    assert command in MUST_DENY


@pytest.mark.parametrize("command", [*UNSPLIT_DECLARATIONS, *UNSPLIT_NUMBERS])
def test_a_bare_declaration_binds_nothing_in_the_real_shell(vault: Path, command: str) -> None:
    if shutil.which("zsh") is None:
        pytest.skip("needs zsh")
    env = {"PATH": "/usr/bin:/bin"}
    subprocess.run(["zsh", "-f", "-c", command], cwd=vault, env=env, capture_output=True, timeout=30, check=False)
    assert not (vault / "RAN").exists()


@pytest.mark.parametrize(
    ("segment", "words"),
    [
        # zsh's words: a `${…}`, `$(…)` or quoted string is one piece of a word, quotes nested in it too
        ('local x=${1:-"a b"} y=$1', ["local", 'x=${1:-"a b"}', "y=$1"]),
        ("typeset q=$${a b} c", ["typeset", "q=$${a b}", "c"]),  # the lexer opens a `${` after `$$` too
        ("export y=$(echo ')') z", ["export", "y=$(echo ')')", "z"]),
        # one never closed: no words, so the declaration isn't taken as a bare one
        ('export y="a', []),
        ("export y=${1", []),
        ("export y=a\\", []),
    ],
)
def test_a_declaration_is_split_into_words_as_zsh_splits_it(segment: str, words: list[str]) -> None:
    assert live_run._written_words(segment) == words
