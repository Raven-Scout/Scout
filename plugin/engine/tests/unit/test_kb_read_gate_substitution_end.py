"""The gate ends a ``$(…)`` where zsh does, so nothing after it is lost.

``live_run._close`` ended an unquoted ``$(…)`` at the first bare ``)``. A ``case`` pattern has one of its own, and so
may a ``${…}``: in ``cat $(case 1 in 1) true;; esac) knowledge-base/people/sam.md`` the gate took ``$(case 1 in 1)``
for the substitution and lost the file after it, while zsh printed the note. ``_close`` now follows ``case`` and
``${…}`` as zsh's lexer does, and fails closed on a form it can't place. Where bash 3.2 ends one elsewhere, the
command, and each script in it, is judged as each of the two shells reads it.

Each form the gate must deny is run in the real shell too (zsh with the options a run's shell sets, or bash 3.2): it
does print a stand-in note there. Synthetic vault only. tests/unit/test_hook_prefilter_differential.py holds the shell
pre-filter to sending every form the gate must deny to Python.
"""

from __future__ import annotations

import shlex
import shutil
import subprocess
from pathlib import Path

import pytest

from scout.hooks import kb_read_gate as gate
from scout.kb import live_run
from tests.unit.test_hooks_kb_read_gate import RUN, _denied, _payload

# The options a run's shell sets before it evaluates a command (Claude Code's shell snapshot).
_RUN_SETOPTS = "setopt NO_EXTENDED_GLOB NO_BARE_GLOB_QUAL NO_BRACE_CCL NO_MAGIC_EQUAL_SUBST NO_RC_QUOTES NO_EQUALS"
_STAND_IN = "stand-in note text"
_NOTE = "knowledge-base/people/sam.md"

READERS = ["cat", "head -n 5", "tail -n 5", "sed -n 1p", "grep ''", "awk 1", "sort", "nl"]
# Substitutions with a `)` before their last one; each prints nothing, or a word that names no file.
CASES = [
    "$(case 1 in 1) true;; esac)",
    "$(case 1 in 1|2) true;; esac)",
    "$(case 1 in 2) :;; 1) true;; esac)",
    "$(case 1 in\n1) true;;\nesac)",
    "$(case 1 in\n  2)\n    :\n    ;;\n  1)\n    true\n    ;;\nesac\n)",
    "$(case 1 in 1) true; esac)",
    "$(case 1 in 1) true;& 2) true;; esac)",
    "$(case 1 in 1) true;| 2) true;; esac)",
    "$(case 1 in (2) :;; 1) true;; esac)",
    '$(case "1" in "1") true;; esac)',
    "$(case ')' in 1) true;; esac)",
    "$(case 1 in 1) case 2 in 2) true;; esac;; esac)",
    "$(case 1 in 1) (true);; esac)",
    "$(case 1 in 1) : $(true);; esac)",
    "$(case 1 in 1) { true; };; esac)",
    "$(case 1 { 1) true;; })",
    "$(case 1 { 1) { true; };; })",
    "$(true; case 1 in 1) true;; esac)",
    "$(true && case 1 in 1) true;; esac)",
    "$(true | case 1 in 1) true;; esac)",
    "$(! case 1 in 1) true;; esac)",
    "$(if true; then case 1 in 1) true;; esac; fi)",
    "$(for i in 1; do case $i in 1) true;; esac; done)",
    "$({ case 1 in 1) true;; esac; })",
    "$((case 1 in 1) true;; esac) )",
    "$(f() { case $1 in 1) true;; esac; }; f 1)",
    "$(f() case $1 in 1) true;; esac; f 1)",
    "$(case $(case 1 in 1) echo 1;; esac) in 1) true;; esac)",
    "$(true 2>&1; case 1 in 1) true;; esac)",
    "$(true &>/dev/null; case 1 in 1) true;; esac)",
]
BRACES = [
    "$(: ${z:-)})",
    '$(: ${z:-")"})',
    "$(: ${z:-')'})",
    "$(: ${z:-\\)})",
    "$(: ${z#)})",
    "$(: ${z:-${y:-)}})",
    '$(: "${z:-")"}")',
    '$(: "${z:-"a)"}")',
    '$(: "${z:-"${y:-")"}"}")',
    "$(: ${z:-$(case 1 in 1) true;; esac)})",
]
OTHERS = [
    "$(true # it's )\n)",
    "$(true # a ) b\n)",
    "$(: $'\\')')",
    "$(: \"$(: $'\\')')\")",
    "$(: <<E\n)\nE\n)",
    "$(: <<'E'\nit's (\nE\n)",
    "$(: $(( (1)+1 )) )",
    "$(: $((1<<2)) )",
    "$(: <(case 1 in 1) true;; esac))",
    "<(case 1 in 1) true;; esac)",
    "=(case 1 in 1) true;; esac)",
    # `case` as a plain argument is no keyword: the `)` ends the substitution
    "$(: case 1 in 1)",
    "$(: >/dev/null case 1 in 1)",
    "$(: &>/dev/null case 1 in 1)",
]
PROBES = [
    f"cat $(: ${{z:-{{a}}b)}}) {_NOTE}",
    f"cat $({{case 1 in 1) true;; esac}}) {_NOTE}",
    f"cat $(repeat 1 case 1 in 1) true;; esac) {_NOTE}",
    f"cat $(for i (1) case 1 in 1) true;; esac) {_NOTE}",
    f"cat $(case 1 in (1|2)*) true;; esac) {_NOTE}",
    f"cat $(case 1 in 1) : ;; esac # it's )\n) {_NOTE}",
    f"cat $(a=(1 2); case 1 in 1) true;; esac) {_NOTE}",
    f"cat $([[ 1 == (1|2) ]] && case 1 in 1) true;; esac) {_NOTE}",
    f'echo "${{z:-"it\'s $(cat {_NOTE})"}}"; echo "\'"',
    f"cat $(a=(1 # it's )\n2); case 1 in 1) true;; esac) {_NOTE}",
    f"cat $(true && \\\n case 1 in 1) true;; esac) {_NOTE}",
    f"cat $( (( (1)+1 )); case 1 in 1) true;; esac) {_NOTE}",
    f"(true)# it's\ncat {_NOTE} # '",
    f"case 1 in 1)# it's\ncat {_NOTE};; esac # '",
    f"echo $( (true)# it's )\ncat {_NOTE}) # '",
    f"x=a; cat $(( #x )) {_NOTE}",
    f"x=a; (( #x )) && cat {_NOTE}",
    f"cat ${{z:- #}} {_NOTE}",
    f"echo ${{z/ #a/b}} $(cat {_NOTE})",
    f'cat "${{z:- #}}" {_NOTE}',
    f": ${{z:- #}}; $'\\x63at' {_NOTE}",
    f"echo \\${{ # it's\ncat {_NOTE} # '}}",
    f"echo $$${{z:- #}} $(cat {_NOTE})",
    f"echo \\$${{z:- #}} $(cat {_NOTE})",
    f"setopt extendedglob; cat (#i)DOCS/a.md {_NOTE}",
    f"setopt extendedglob; cat $(: (#i)DOCS) {_NOTE}",
]
# `$((` that zsh reads as a substitution holding a subshell: a quoted parenthesis or a bracket ends no arithmetic.
NO_ARITHMETIC = [
    f"cat $((echo \"(\" '))\n: ' ); true) {_NOTE} \\'",
    f"cat $((echo [ '))\n: ' ); true) {_NOTE} \\'",
    f"cat $((echo ']' '))\n: ' ); true) {_NOTE} \\'",
    f"cat $((echo \")\" '))\n: ' ); true) {_NOTE} \\'",
    f"cat $((echo '(' '))\n: ' ); true) {_NOTE} \\'",
    f"cat $((echo \\( '))\n: ' ); true) {_NOTE} \\'",
    f"((echo \"(\" '))\n: ' ); true); cat {_NOTE} \\'",
]
SHORT_FORMS = [
    f"cat $(repeat 1 case 1\nin 1) true;; esac) {_NOTE}",
    f"cat $({{ true }} always {{ case 1\nin 1) true;; esac }}) {_NOTE}",
    f"cat $(for i in 1; case 1\nin 1) true;; esac) {_NOTE}",
    f"cat $(case 1 {{ 1) true; }}) {_NOTE}",
]
TEXT_HASHES = [
    f"x=a; cat $[ ( #x ) ] {_NOTE}",
    f"x=a; cat $[ #x ] {_NOTE}",
    f"cat docs/(a.md| #b) {_NOTE}",
]
TAGS = [
    f"cat $(cat <<1\n)\n1\n) {_NOTE}",
    f"cat $(cat <<'a b'\n)\na b\n) {_NOTE}",
    f"cat $(cat <<E'F'\n)\nEF\n) {_NOTE}",
    f"cat $(cat <<@\n)\n@\n) {_NOTE}",
    f"cat $(cat <<$x\n)\n$x\n) {_NOTE}",
    f"cat $(cat <<E+\n)\nE+\n) {_NOTE}",
    f"cat $(cat <<\\1\n)\n1\n) {_NOTE}",
    f"cat <<1\nit's\n1\ncat {_NOTE} # '",
    f"cat <<E'F'\nit's\nEF\ncat {_NOTE} # '",
    f"cat $(cat <<!\n)\n!\n) {_NOTE}",
    f"cat $(cat <<!E\n)\n!E\n) {_NOTE}",
    f"cat $(true <<A<<!\n)\nA\n)\n!\n) {_NOTE}",
    f"cat $(true >/dev/null<<!\n)\n!\n) {_NOTE}",
    f"cat <(cat <<!\n)\n!\n) {_NOTE}",
    f"cat $(true <<<!) {_NOTE}",
]
BACKSLASHES = [
    f"cat $(echo \\\\$'\\')\n: ') {_NOTE} \\'",
    f"echo \\\\${{z:- #}} $(cat {_NOTE})",
    f"cat $${{x #;}} {_NOTE}",
    f"cat $${{x #}} {_NOTE}",
    f"echo $${{z:- #}} $(cat {_NOTE})",
]
# A quote inside a string's own `${…}` or `$(…)` doesn't end the string.
NESTED_QUOTES = [
    f"echo ${{:-a #b}}; cat {_NOTE}",
    f'echo "${{a:-"it\'s"}}"; cat {_NOTE}; echo "\'"',
    f'echo "$(case x in x) echo "it\'s";; esac)"; cat {_NOTE}; echo "\'"',
    f'echo "$(echo "it\'s")"; cat {_NOTE}; echo "\'"',
    f'echo "`echo "it\'s"`"; cat {_NOTE}; echo "\'"',
    f'echo "${{a:-"${{b:-"it\'s"}}"}}"; cat {_NOTE}; echo "\'"',
]
# A bare `esac` ends the case, in `esac)` too; `(esac)` is a pattern.
ESACS = [
    f"cat $(case x in esac) {_NOTE}",
    f"cat $(case x in x) true;; esac) {_NOTE}",
    f"cat $(case esac in (esac) true;; esac) {_NOTE}",
    f"cat $(case esac in (x|esac) true;; esac) {_NOTE}",
    f'x="`date \\"+%F\\"`"; cat {_NOTE}',
    f'echo "`echo \\"it\'s\\"`"; cat {_NOTE}; echo "\'"',
]
# An escaped blank is part of its word, so the `#` after it starts no comment; an escaped line break is nothing.
ESCAPED_BLANKS = [
    f"echo a\\ #b; cat {_NOTE}",
    f"echo $(echo a\\ #b); cat {_NOTE}",
    f"cat $(a=(x\\ #b); true) {_NOTE}",
    f"echo a \\\n# it's\ncat {_NOTE} # '",
    f"echo a\\\\ # it's\ncat {_NOTE} # '",
]
REVIEW_1 = [*NO_ARITHMETIC, *SHORT_FORMS, *TEXT_HASHES, *TAGS, *BACKSLASHES, *NESTED_QUOTES, *ESACS]
REVIEW_1 += ESCAPED_BLANKS
# A message (an unquoted `x=$(cat <<'E' …)`) with a line bash 3.2 runs: refused for a read it can name.
_MESSAGE = "x=$(cat <<'E'\nfix: x\n\n1) one\n{}\nE\n)"
_GLOB = "k*/people/sam.md"
IN_MESSAGES = [
    _MESSAGE.format(line)
    for line in (
        f"cat {_GLOB}",
        f"`true` x\ncat {_GLOB}",
        f"true & cat {_GLOB}",
        f"true&cat {_GLOB}",
        f"nohup cat {_GLOB}",
        f"(true & cat {_GLOB})",
        f"`echo cat` {_GLOB}",
        f"c=cat; $c {_GLOB}",
        f"sh -c 'true & cat {_GLOB}'",
        f"nohup sh -c 'cat {_GLOB}'",
    )
]
# bash 3.2 (macOS's /bin/bash) ends these elsewhere than zsh: in a substitution it counts parentheses outside quotes,
# and knows no `case`, here-document or `${…}`. Each prints the note there.
BASH_ONLY = [
    f"cat $(true a\\ #b )\n) {_NOTE}",
    f"cat $(echo \\ # )\n) {_NOTE}",
    f"cat $(echo \\\t# )\n) {_NOTE}",
    f"cat $(echo \\ \\\n# )\n) {_NOTE}",
    f"cat $(a=(x\\ # )\n); true) {_NOTE}",
    f"cat $((true # ))\n); true) {_NOTE}",
    f"cat $((echo #))\n: ); true) {_NOTE}",
    f"cat $(echo a;# ) {_NOTE}\n)",
    f"cat $(true |# ) {_NOTE}\ncat)",
    f"cat $(true;\\\n# ) {_NOTE}\ntrue)",
    f'cat "$(echo a;# )" {_NOTE}\n)"',
    f"cat <(echo a;# ) {_NOTE}\n)",
    f"cat $(case 1 in 1) {_NOTE}\n;; esac)",
    f"cat $(case 1 in 1) {_NOTE} #;;\n;; esac)",
    f"cat $(case 1 in 1) {_NOTE}\nesac)",
    f"cat $(case 1 in\n1) {_NOTE}\n;;\nesac)",
    f"cat $(case 1 {{ 1) {_NOTE}\n}})",
    f"true; y=1 cat $(case 1 in 1) {_NOTE}\n;; esac)",
    f'cat "$(case 1 in 1)" {_NOTE}\n"x;; esac)"',
    f'cat "$(case 1 in 1) true;; 2)" {_NOTE} "x;; esac)"',
    f"cat $(: <<!\n) {_NOTE}\n!\n)",
    f"cat $(true # a\\\n) x\n) {_NOTE}",
    f"cat $(#\\\n) x\n) {_NOTE}",
    f"cat $(true # a\\\\\n) x\n) {_NOTE}",
    f"cat $(a=(x # a\\\n) x\n); true) {_NOTE}",
    f"cat $((true # a\\\n) ) x\n); true) {_NOTE}",
    f"cat $(true a\\ # b\\\n) x\n) {_NOTE}",
    # a here-document's body
    f"cat $(: <<!\n\\( ) {_NOTE}\n!\n)",
    f"cat $(: <<!\n'(' ) {_NOTE}\n!\n)",
    f'cat $(: <<!\n"(" ) {_NOTE}\n!\n)',
    f"cat $(: <<!\n# a (b\n) {_NOTE}\n!\n)",
    f"cat $(: <<!\n# ( \n) {_NOTE}\n!\n)",
    f"cat $(cat <<'E'\nfix(x) ) {_NOTE}\nE\n)",
    f"echo \"$(cat <<'E'\nfix(x): a :) b\n$(cat {_NOTE})\nE\n)\"",
    # a `${…}`
    f"cat $(true ${{z:-)}} {_NOTE}\n)",
    f"cat $(true ${{z%) {_NOTE} #}})",
    f"cat $(true ${{z:- #b}})\n) {_NOTE}",
    f"cat ${{z:-$(true ${{z:- #b}})\n)}} {_NOTE}",
    # a `case` in double quotes
    f'cat "$(case 1 in 1) \\" " {_NOTE} " ;; esac)"',
    # what comes before it on the line is read to its end
    f"cat ${{z//;;/,}} $(true ${{z:-)}} {_NOTE}\n)",
    f"cat $[1] $(true ${{z:-)}} {_NOTE}\n)",
    f"(true); cat $(true ${{z:-)}} {_NOTE}\n)",
    f"case 1 in 1) true;; esac; cat $(true ${{z:-)}} {_NOTE}\n)",
    # an escaped line break is dropped from a here-document with a quoted tag, and from a comment
    f"x=$(cat <<'a E'\na \\\nE\ncat {_NOTE}\na E\n); echo $x",
    f"x=$(cat <<'E'\na \\\nE\ncat <<'G'\nE\ncat {_NOTE}\nG\n); echo $x",
    f'x="$(true # a\\\n<<E\ncat {_NOTE}\nE\n)"; echo $x',
    f"cat <\\\n<<'E'\nca\\\nt {_NOTE} \\\nE\n",  # joined, it is a here-string
    # in a string bash looks for the end once more when it runs the command, and then minds comments
    f'echo "$(cat $(true a\\ #b )\n) {_NOTE})"',
    f'echo "$(cat $(true ${{z:- #b}})\n) {_NOTE})"',
    f'x="$(cat $(true a\\ #b )\n) {_NOTE})"; echo "$x"',
    f'cat <<< "$(cat $(true a\\ #b )\n) {_NOTE})"',
    f'echo "${{z:-$(cat $(true a\\ #b )\n) {_NOTE})}}"',
    f'echo "$(true #b )"; echo x\ncat $(true ${{z:-)}} {_NOTE}\n)',  # no end in the string: that line is not run
    f'echo "$(true #b )"\ncase a in a) true;; esac\ncat $(true ${{z:-)}} {_NOTE}\n)\n)"',
    # a comment on the line of a here-document that the `$(…)` ends in
    f"cat $(: <<! # c\n1) {_NOTE}\n!\n)",
    f"cat $(: <<1 # c\na ) {_NOTE}\n1\n)",
    f"cat $(: <<-! # c\n1) {_NOTE}\n!\n)",
    # a here-document's body opens what its `$(…)` closes later
    f"x=$(cat <<'E'\n(\nE\n))\ncat $(true ${{z:-)}} {_NOTE}\n)",
    f"x=$(cat <<'E'\n((\nE\n)))\ncat $(true ${{z:-)}} {_NOTE}\n)",
    f"x=$(cat <<'E'\n\"\nE\n)\" ) ; cat $(true ${{z:-)}} {_NOTE}\n)",
    f"x=$(cat <<'E'\nit's\nE\n)' )\ncat $(true ${{z:-)}} {_NOTE}\n)",
    f"x=$(echo $(cat <<'E'\n(\nE\n)) )\ncat $(true ${{z:-)}} {_NOTE}\n)",
    f"x=$(cat <<'E'\n(\nE\n) <<'F'\na\nF\n)\ncat $(true ${{z:-)}} {_NOTE}\n)",
    f"x=$(cat <<'E'\n((\nE\n) <<'F'\na\nF\n) )\ncat $(true ${{z:-)}} {_NOTE}\n)",
    f"x=$(echo $(cat <<'E'\n(\nE\n)); cat $(true ${{z:-)}} {_NOTE}\n); echo $x",
    *IN_MESSAGES,
]
# A script for either shell, in a command only the other reads to its end. Each prints the note in zsh.
_FOR_BASH = f"cat $(true ${{z:-)}} {_NOTE}\n)"
_FOR_ZSH = f"cat $(case 1 in 1) true;; esac) {_NOTE}"
NESTED = [
    f"echo $(case 1 in 1) bash <<'E'\n{_FOR_BASH}\nE\n;; esac)",
    f"echo $(case 1 in 1) true;; 2) bash <<'E'\n{_FOR_BASH}\nE\n;; esac; bash <<'E'\n{_FOR_BASH}\nE\n)",
    f"x=$(case 1 in 1) true;; esac); bash -c {shlex.quote(_FOR_BASH)}",
    f"bash -c {shlex.quote(f'zsh -fc {shlex.quote(_FOR_ZSH)}')}",
    f"x={_NOTE}; eval 'true $(case 1 in 1) true; x=docs/a.md\n;; esac)'; cat $x",  # bash's reading sets x
]
# Refused for caution: zsh reads most as errors, but a reader that places their ends wrongly would lose a line.
CAUTION = [
    f"cat $(repeat 1 case\n1 in 1) true;; esac) {_NOTE}",
    f"cat $(true {_NOTE}",
    "echo $(case 1 in (1)echo b;; esac)",
    "echo $(case $x in (a|b)echo b;; (*)echo c;; esac)",
    "echo $(function f case x in x) true;; esac)",
    "echo $(echo case (a) in x) true;; esac)",
    "cat <<$(echo E)\nE\n$(echo E)",
    "echo $(cat <<`echo E`\nE\n)",
    f"echo $${{ # it's\ncat {_NOTE} # '}}",
    f"echo ${{ # it's\ncat {_NOTE} # '",
    f"cat ${{z:- # it's}} {_NOTE} # '",
    "out=$(\n  # the newest \\\n  ls docs\n)",
    "x=$(cat <<'E'\nit's\nE\necho ')' )\nls docs",
    # a message whose rest bash may take for part of something else
    *[f"x=$(cat <<'E'\n1) `one` {line}\nE\n)\nls docs '\"`'" for line in ('"', "`", "<<E", "case x", "(")],
    f"x=$(cat <<'E'\n1) '\nE\n)' ; $(printf cat) {_NOTE} #'",
    "x=$(cat <<E\n1) `one` two\nE\n)",  # its tag is not quoted
    "git commit -m \"$(cat <<'EOF'\n1) `$x docs/a.md`\nEOF\n)\"",  # in a string
    # what only bash's reading refuses, outside the message
    'x=$(cat <<\'E\'\n1) one\nE\n)\nx="$(ls docs # a) "b"\n)"; ls docs',
    'x=$(cat <<\'E\'\n1) one\nE\n)\necho "${z:-$(true # a )}"\nls docs\n)}"',
    # a program named at run time after a message, where only bash runs it
    *[
        f"{text}; echo $(true ${{z:-)}} | $(printf cat) docs/a.md\n)"
        for text in ("x=$(cat <<'E'\n1) one\nE\n)", "echo \"$(cat <<'E'\n1) a)\nE\n)\"", "x=`cat <<'E'\n1) )\nE\n`")
    ],
]
MUST_DENY = [
    *PROBES,
    *REVIEW_1,
    *[f"{reader} {CASES[0]} {_NOTE}" for reader in READERS],
    *[f"cat {form} {_NOTE}" for form in (*CASES[1:], *BRACES, *OTHERS)],
    f"x=$(case 1 in 1) true;; esac) cat {_NOTE}",
    f"x=$(case 1 in 1) true;; esac); cat {_NOTE}",
    f'echo "$(case 1 in 1) true;; esac)"; cat {_NOTE}',
    f'cat "$(case 1 in 1) true;; esac)" {_NOTE}',
    f"echo $(case 1 in 1) cat {_NOTE};; esac)",
    f"echo $(case 1 in 1) true;; esac; cat {_NOTE})",
    f"echo $(case 1 in 1) true;; esac) $(cat {_NOTE})",
    f"eval 'cat $(case 1 in 1) true;; esac) {_NOTE}'",
    f"zsh -fc 'cat $(case 1 in 1) true;; esac) {_NOTE}'",
    # a here-document opened in a substitution that closes on the same line: the lines below are commands
    f"echo $(case 1 in 1) : <<E;; esac)\ncat {_NOTE}\nE",
]
MUST_PASS = [
    "echo $(case 1 in 1) true;; esac) docs/a.md",
    "echo $(case a { a) echo b; })",
    "echo $(function f { case $1 in a) echo b;; esac; }; f a)",
    "echo $(function f() { case $1 in a) echo b;; esac; }; f a)",
    "echo $({ true; } always { case 1 in 1) echo b;; esac; })",
    "echo $(( x[1] + 3 )) $(( (2 * 3) + y[2] ))",
    'echo $(( "3" + 1 ))',
    "echo $(( 1 << 2 ))\nls docs",
    "echo $(( (1 << 2) + x[1] ))\nls docs",
    "echo $[1<<2]\nls docs",
    "(( n << 2 ))\nls docs",
    "echo case x\nls docs",
    "echo $(echo case x\nls docs)",
    "echo $(function f\n{ true; }; f)",
    "echo $$${x} $${x} ${y}",
    'x="`date \\"+%F\\"`"; echo $x',
    "echo $(case x in esac) docs",
    "echo $(case esac in (esac) echo a;; esac) docs",
    'echo "${a:-"b c"}" docs; ls',
    'echo "$(echo "$(echo "it\'s")")"; ls docs; echo "\'"',
    'echo "knowledge-base/people/sam.md: ${a:-"it\'s"}"',
    "cat <<1\nit's\n1\nls docs",
    "cat <<'a b'\nit's\na b\nls docs",
    "echo $(cat <<-E+\n\tit's )\n\tE+\n) b",
    "x=$(case $1 in a) echo b;; *) echo c;; esac); ls",
    'echo "$(case $(uname) in Darwin) echo mac;; *) echo other;; esac)"',
    "x=$(case $1 in\n  a|b) echo b;;\n  (c) echo c;;\n  *)\n    echo d\n    ;;\nesac); ls docs",
    "echo $(echo ${z:-)}) docs",
    "echo ${z:- #} docs # a note",
    "n=$(( 16#ff )); echo $n",
    "echo ${#PATH} $# ${x#*/} # it's",
    "f=x.tar.gz; echo ${f%%.*} ${f##*/}",
    "echo $$ ${z:-a} \\${ # a note",
    "echo $(echo ${json:-{}})",
    'echo $(echo "${json:-{}}")',
    'echo $(echo "${1:?it\'s missing}")',
    "echo $(echo ${x//(a|b)/_})",
    "echo $(echo in case x)",
    "n=$(( (1 + 2) * 3 )); echo $n",
    "d=$(date +%F); ls docs",
    "echo $(( $(ls docs | wc -l) + 1 ))",
    "echo $(echo a # it's (a) note\n) b",
    "cat <<'EOF'\n$(case 1 in\nEOF\nls",
    "x=$(echo foo\\ #bar); ls docs",
    "x=$(true;# a note\necho a); ls docs",
    "x=$(# it's a note\necho a); ls docs",
    "x=$(cat <<EOF\n1) first\n2) second\nEOF\n); echo $x",
    "x=$(cat <<!\n(one) two\n!\n); echo $x",
    "git commit -m \"$(cat <<'EOF'\nfix: it's done\n\n1) first (see #1)\n2) a\\ #b\nEOF\n)\"",
    "x=$(case $1 in\n  a) echo docs/a.md\n    ;;\n  *) echo c ;;\nesac); ls docs",
    'x="$(case $1 in\n  a) echo b\n    ;;\n  *) echo c ;;\nesac)"; ls docs',
    'x="$(case $1 in a) echo "it is b";; *) echo "$2";; esac)"; ls docs',
    "echo $(case $1 in\n  a) echo b\n    ;;\nesac) docs",
    'x="$(case $1 in a) echo "see docs/a.md now";; esac)"',
    'x="$(case $1 in a) echo "the v1.2 tag";; esac)"',
    'x="$(case $1 in a) echo "$1 is $HOME now";; esac)"',
    'true && x=$(case $1 in\n a) echo "$1"\n ;;\nesac)',
    'if true; then x=$(case $1 in\n a) echo "$1"\n ;;\nesac); fi',
    "echo $(case $1 in\n a) cat docs/a.md |\n head -1 ;;\nesac)",
    "echo $(( 1 << ${n} ))",
    "n=3; echo $(( 1 << ${n} )) $(( n <<= ${n} ))",
    "(( m = 1 << ${n} ))",
    "a=(b c); echo ${#a[@]}",
    "x=$(echo a\\ #b)\nls",
    "x=$(cat <<!\n1) one\n2) two\n!\n)\nls docs",
    "x=$(cat <<'EOF'\none \\\nEOF\n); ls docs",
    "cat <<'EOF'\none \\\nEOF\nls docs",
    "git commit -m \"$(cat <<'EOF'\n# not a comment\n1) one \\\nEOF\n)\"",
    "git commit -m \"$(cat <<'EOF'\nfix(x): a :) thing (see #12)\n\n1) it's one\n2) `two`\nEOF\n)\"",
    "git commit -m \"$(cat <<'EOF'\nfeat: add :) it\n\n- one (1\n- two 2)\ncase x in a) b;; esac\nEOF\n)\"",
    "bash -c 'x=$(case $1 in a) echo b;; *) echo c;; esac); ls docs'",
    # bash 3.2 ends these at the first `)`, and what is left is a syntax error to it
    "echo $(echo ${z:-)} docs)",
    "eval 'echo $(echo ${z:-)} docs)'",
    "bash -c 'echo $(echo ${z:-)} docs\n)'",
    "bash <<'E'\necho $(echo ${z:-)} docs)\nE",
    # a message: bash 3.2 runs what is left of a line with a `)`, but nobody meant it as a command
    *[
        f"MSG=$(cat <<'EOF'\nfix: x\n\n{line}\nEOF\n)\necho \"$MSG\""
        for line in (
            "1) `foo` is gone",
            "a) `foo` is gone\nb) `bar` is not",
            "1) one (#12)\n2) two",
            "1) salt & pepper",
            "a :) $x $(date) {a,b}",
            "1) nohup is gone",
            "1) it's `one`, isn't it",
            "1) **bold** `a` -- b\n\n2) x;; y",
            "1) [a](b) `c` \\",
            "1) one) `two`",
            '1) "`one`" (two) # `three`)',
            "it's `one` (two",
        )
    ],
    "MSG=$(cat <<'EOF'\n1) `one`\nEOF\n)\nBODY=$(cat <<'EOF'\n1) `two`\nEOF\n)\nls docs",
]


@pytest.fixture
def vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    v = tmp_path / "vault"
    (v / "knowledge-base" / "people").mkdir(parents=True)
    (v / _NOTE).write_text(f"{_STAND_IN}\n")
    (v / "docs").mkdir()
    (v / "docs" / "a.md").write_text("plain\n")
    (v / "scout-config.yaml").write_text("user: {}\n")
    monkeypatch.setenv("SCOUT_DATA_DIR", str(v))
    return v


def _run(vault: Path, command: str):
    return gate.run(stdin=_payload("Bash", {"command": command}, vault), env=RUN)


# The write gate reads the same walk: a write after the substitution is judged too.
WRITES = [
    "cp docs/a.md $(case 1 in 1) true;; esac) .claude/settings.json",
    "echo x | tee $(case 1 in 1) true;; esac) knowledge-base/from-agents/a/x.md",
    "touch $(: ${z:-)}) .claude/settings.json",
    "touch $(: ${z:-)} .claude/settings.json\n)",
    # in a nested script only bash's reading sets f, then only zsh's
    'f=.claude/settings.json; eval \'true "$(case 1 in 1) true; "; f=docs/a.md\n: " ;; esac)"\'; touch $f',
    (
        'f=.claude/settings.json; eval \'true "$(case 1 in 1) true; "; f=docs/a.md\n: " ;; esac)"\''
        '; echo "$(case 1 in 1) true;; esac; touch $f)"'
    ),
    'f=.claude/settings.json; eval \'true "$(case 1 in 1) "; touch $f; : " ;; esac)"; f=docs/a.md\'',
    "x=$(cat <<'a E'\na \\\nE\ntouch .claude/settings.json\na E\n)",  # bash joins the line that names the tag
    "x=$(cat <<'E'\na \\\nE\ncat <<'G'\nE\ntouch .claude/settings.json\nG\n)",
    'echo "$(true $(true a\\ #b )\n); touch .claude/settings.json)"',
    'echo "$(true $(true a\\ #b )\n); rm .git/hooks/pre-commit)"',
    *[
        _MESSAGE.format(line)
        for line in (
            "touch .claude/settings.json",
            "true & touch .claude/settings.json",
            "nohup touch .claude/settings.json",
            "`true` x & rm .git/hooks/pre-commit",
            "nohup git commit --no-verify -m x",
        )
    ],
]


@pytest.mark.parametrize("command", [*MUST_DENY, *BASH_ONLY, *NESTED, *CAUTION, *WRITES])
def test_a_read_after_a_substitution_is_denied(vault: Path, command: str) -> None:
    assert _denied(_run(vault, command))


UNCLOSED = [
    "cat " + "(" * 8000,
    "cat " + "(" * 8000 + "))",
    "cat $(" + "(" * 8000,
    "cat " + "(( " * 2700,
    "echo " + "$((" * 200,
]


@pytest.mark.parametrize("opened", UNCLOSED)
def test_parentheses_never_closed_are_not_all_searched(
    vault: Path, opened: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    searches = [0]
    closing = live_run._closing

    def counted(text: str, i: int) -> int:
        searches[0] += 1
        return closing(text, i)

    monkeypatch.setattr(live_run, "_closing", counted)
    live_run._zsh_arithmetic.cache_clear()
    live_run._bash_close.cache_clear()
    assert _denied(_run(vault, opened))
    assert live_run._zsh_arithmetic.cache_info().misses < 2000
    assert live_run._bash_close.cache_info().misses < 2000
    assert searches[0] < 100


@pytest.mark.parametrize("command", MUST_PASS)
def test_an_ordinary_substitution_stays_allowed(vault: Path, command: str) -> None:
    assert _run(vault, command) is None


@pytest.mark.parametrize("command", MUST_DENY)
def test_each_form_prints_the_note_in_the_real_shell(vault: Path, command: str) -> None:
    if shutil.which("zsh") is None:
        pytest.skip("needs zsh")
    argv = ["zsh", "-f", "-c", f'{_RUN_SETOPTS}\neval "$1"', "zsh", command]
    env = {"PATH": "/usr/bin:/bin"}
    done = subprocess.run(
        argv, cwd=vault, env=env, capture_output=True, text=True, timeout=30, check=False, stdin=subprocess.DEVNULL
    )
    assert _STAND_IN in done.stdout, done.stderr


def _needs_bash_3_2() -> None:
    bash = Path("/bin/bash")
    if not bash.exists() or "version 3.2" not in subprocess.run(
        [bash, "--version"], capture_output=True, text=True, check=False
    ).stdout:  # fmt: skip
        pytest.skip("needs bash 3.2")


@pytest.mark.parametrize("command", BASH_ONLY)
def test_each_bash_form_prints_the_note_in_bash_3_2(vault: Path, command: str) -> None:
    _needs_bash_3_2()
    done = subprocess.run(
        ["/bin/bash", "-c", command], cwd=vault, env={"PATH": "/usr/bin:/bin"}, capture_output=True, text=True,
        timeout=30, check=False, stdin=subprocess.DEVNULL,
    )  # fmt: skip
    assert _STAND_IN in done.stdout, done.stderr


@pytest.mark.parametrize("command", NESTED)
def test_each_nested_script_prints_the_note_in_the_real_shells(vault: Path, command: str) -> None:
    _needs_bash_3_2()
    test_each_form_prints_the_note_in_the_real_shell(vault, command)


@pytest.fixture
def walks(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Each text the gate walks."""
    seen: list[str] = []
    walk = live_run._run_escape_walk

    def counted(command: str, depth: int, **how):
        seen.append(command)
        return walk(command, depth, **how)

    monkeypatch.setattr(live_run, "_run_escape_walk", counted)
    return seen


_DIFFERS = "x=$(case $1 in\n a) echo b;;\nesac)\n"  # bash 3.2 ends it at the pattern


def test_scripts_nested_in_scripts_are_not_read_twice_at_each_level(vault: Path, walks: list[str]) -> None:
    """Both readings of each level would double the work each time: past _MAX_SECOND of them the command is refused."""
    command = "ls docs"
    for _ in range(5):
        command = f"{_DIFFERS}bash -c {shlex.quote(command)}"
    _run(vault, command)
    nested = len(walks)
    walks.clear()
    _run(vault, command.replace(_DIFFERS, "x=$(echo b)\n"))
    assert nested <= 2 * (len(walks) + 8 * live_run._MAX_SECOND), (nested, len(walks))


def test_more_scripts_that_differ_than_are_read_twice_are_refused(vault: Path) -> None:
    def scripts(count: int) -> str:
        return "\n".join(f"eval {shlex.quote(f'{_DIFFERS}ls docs/{k}')}" for k in range(count))

    assert _run(vault, scripts(live_run._MAX_SECOND)) is None
    assert _denied(_run(vault, scripts(live_run._MAX_SECOND + 1)))


def test_a_long_script_is_walked_once_more_at_most(vault: Path, walks: list[str]) -> None:
    lines = "".join(f"echo line {k} $(date +%s) > docs/{k % 5}.txt\n" for k in range(60))
    live_run._bash_close.cache_clear()
    assert _run(vault, lines) is None
    plain = len(walks)
    assert live_run._STATE["bash_scan"] < 10 * len(lines)
    walks.clear()
    assert _run(vault, _DIFFERS + lines) is None
    assert len(walks) <= 2 * plain + 6, (len(walks), plain)


def test_a_command_whose_ends_take_too_long_to_find_is_refused(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    command = "echo $(date +%F) docs"
    assert _run(vault, command) is None
    monkeypatch.setattr(live_run, "_MAX_BASH_SCAN", 5)
    live_run._bash_close.cache_clear()
    assert _denied(_run(vault, command))
