"""kb-read-gate judges the command that follows a ``[[ … ]]`` test with no separator between them.

zsh ends a test at its ``]]`` and runs what follows: ``if [[ -n x ]] cat <note>``, ``while [[ … ]] { cmd }``, ``elif
[[ … ]] then cmd`` (bash takes the ``then`` and ``do`` forms too). The walk both gates use took ``[[`` for the
segment's only command and judged nothing after it, reads and writes alike, and so did the read gate's check of
folder-wide readers (``grep -r``, ``find``, ``xargs``). :func:`scout.kb.live_run.zsh_ended_tests` now puts a separator
after the test for both, so what follows is a command of its own. ``(( … ))`` already ended where it closes, and
``[ … ]`` is a plain command zsh wants a separator after.

Each read the gate must deny is checked in the real /bin/zsh too, with the options a run's shell sets: it does print
a stand-in note there. Synthetic vault and stand-in files only; these tests call the gate directly (the prefilter
runs them in test_hook_prefilter_differential).
"""

from __future__ import annotations

import re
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

_B = "\\"  # one backslash
_RUNNERS = (("eval", ""), ("zsh -fc", ""), ("bash -c", ""), ("trap", " EXIT"))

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
    # readers of a whole folder, or of the paths fed to them
    "if [[ -n x ]] grep -r stand .",
    "if [[ -n x ]] find . -name n.md -exec cat {} +",
    "if [[ -n x ]] find . -name n.md | xargs cat",
    f"if [[ -n x ]] xargs cat <<< {_NOTE}",
    "if [[ -n x ]] tar cf - .",
    "if [[ -n x ]] git grep --no-index stand",
    "if [[ -n x ]] cat **/n.md",
    "while [[ -n x ]] {grep -r stand .; break}",
    "cat <<'EOF'\nit's\nEOF\nif [[ -n x ]] grep -r stand .; echo 'a'",
    "if [[ -n x ]] >docs/o grep -r stand .",
    "if [[ -n x ]] then grep -r stand .; fi",
    "zsh -c 'if [[ -n x ]] grep -r stand .'",
    # redirects to all output, or to what the test can't read
    f"if [[ -n x ]] &> >(cat) {_CAT}",
    f"if [[ -n x ]] &>> >(cat) {_CAT}",
    f"if [[ -n x ]] 2>docs/e &> >(cat) {_CAT}",
    f"if [[ -n x ]] &> >(cat) then {_CAT}; fi",
    f"if [[ -n x ]] &> >(cat) eval '{_CAT}'",
    f"if [[ -n x ]] &> >(cat) sh -c '{_CAT}'",
    f"if [[ -n x ]] 2> >(cat) {_CAT}",
    f"if [[ -n x ]] < <(echo a) {_CAT}",
    # quotes inside a substitution's quotes, a comment's `#` that isn't one, and a test left open, then another
    f"if [[ -n ${{:-a #b}} ]] {_CAT}\n[[ a ]]",
    f'if [[ -n "$(echo "it\'s")" ]] {_CAT}; echo "\'"; [[ a ]]',
    f'if [[ -n "$(echo "it\'s")" ]] {_CAT}; echo "\'" ]]',
    f'echo "$(echo "it\'s")"; if [[ -n x ]] {_CAT}; echo "\'"',
    f'echo "$(echo "it\'s")"; if [[ -n "\'" ]] {_CAT}',
    # a select loop, which takes its words as a for loop does
    "if [[ -n x ]] select f in k*/p*/n.md; do cat $f; break; done <<< 1",
    "select f in k*/p*/n.md; do cat $f; break; done <<< 1",
    "select f (k*/p*/n.md) { cat $f; break } <<< 1",
    # the same in text a command runs: eval's, a nested shell's
    "eval 'if [[ -n x ]] grep -r stand .'",
    'eval "if [[ -n x ]] grep -r stand ."',
    "eval 'if [[ -n x ]] find . -name n.md -exec cat {} +'",
    f"eval 'if [[ -n x ]] xargs cat <<< {_NOTE}'",
    "eval \"eval 'if [[ -n x ]] grep -r stand .'\"",
    "f() { eval 'if [[ -n x ]] grep -r stand .' }; f",
    "zsh -c \"eval 'if [[ -n x ]] grep -r stand .'\"",
    # a `]]` that goes on from its word, or that its word goes on from, ends no test
    "if [[ -n ${x}]] ]] grep -r stand .",
    f"if [[ -n ${{x}}]] ]] sh -c '{_CAT}'",
    "if [[ -n $(echo)]] ]] grep -r stand .",
    "if [[ -n `echo a`]] ]] grep -r stand .",
    "if [[ x != (a)]] ]] grep -r stand .",
    "if [[ x != a(b)]] ]] grep -r stand .",
    "if [[ -n {b}]] ]] grep -r stand .",
    "if [[ -n a{b,c}]] ]] grep -r stand .",
    "if [[ x != <1-2>]] ]] grep -r stand .",
    "if [[ -n x\\ ]] ]] grep -r stand .",
    "if [[ -n ]]{a} ]] grep -r stand .",
    "if [[ x != ]](a) ]] grep -r stand .",
    "if [[ x != ]]<1-2> ]] grep -r stand .",
    f"if [[ x != !(a)]] && -n y ]] {_CAT}",
    # but one after a group of conditions does
    f"if [[ (-n x)]] {_CAT}",
    f"if [[ ! (x == y)]] {_CAT}",
    f"if [[ x == x && ((-n x))]] {_CAT}",
    # a quote escaped inside a string's backquotes
    f'x="`echo \\"it\'s\\"`"; if [[ -n x ]] {_CAT}; echo "\'" \'"`"\'',
    f'if [[ -n "`echo \\"it\'s\\"`" ]] {_CAT}; echo "\'"',
    # a shell option or a named folder set straight after a test
    "if [[ -n x ]] setopt globdots; cat ~/*/new-key",
    "if [[ -n x ]] setopt extendedglob; cat ~/(#i).SCOUT-secrets/new-key",
    "if [[ -n x ]] setopt kshglob; cat ~/@(.scout-secrets)/new-key",
    "if [[ -n x ]] setopt braceccl; cat ~/{.}scout-secrets/new-key",
    "if [[ -n x ]] emulate ksh; cat ~/@(.scout-secrets)/new-key",
    "if [[ -n x ]] set -$(echo 4); cat ~/*/new-key",
    "if [[ -n x ]] options[globdots]=on; cat ~/*/new-key",
    "if [[ -n x ]] zsh -f4c 'cat ~/*/new-key'",
    "if [[ -n x ]] bash -O dotglob -c 'cat ~/*/new-key'",
    "if [[ -n x ]] trap 'setopt globdots' DEBUG; cat ~/*/new-key",
    "if [[ -n x ]] hash -d k=knowledge-base/projects; cat ~k/n.md",
    "eval 'if [[ -n x ]] hash -d k=knowledge-base/projects'; cat ~k/n.md",
    # the code a trap runs later, after a test or not
    "trap 'if [[ -n x ]] grep -r stand .' EXIT",
    "if [[ -n x ]] trap 'grep -r stand .' EXIT",
    "trap -- 'grep -r stand .' EXIT; cd docs; cd ..",
    f"trap 'xargs cat <<< {_NOTE}' EXIT",
    "trap 'find . -name n.md -exec cat {} +' EXIT",
    "f() { trap 'grep -r stand .' EXIT }; f",
    "( trap 'grep -r stand .' EXIT )",
    "{ trap 'grep -r stand .' EXIT; }",
    "true && trap 'grep -r stand .' EXIT",
    "builtin trap 'grep -r stand .' EXIT",
    "eval \"trap 'grep -r stand .' EXIT\"",
    "zsh -c \"trap 'grep -r stand .' EXIT\"",
    "bash -c \"trap 'grep -r stand .' EXIT\"",
    "trap 'grep -r stand .' 0",
    "trap $'grep -r stand .' EXIT",
    "trap grep\\ -r\\ stand\\ . EXIT",
    "trap 'grep -r stand .' DEBUG; true",
    "trap 'grep -r stand .' ERR; false",
    "trap 'grep -r stand .' ZERR; false",
    "trap 'grep -r stand .' USR1; kill -USR1 $$",
    "trap 'eval \"grep -r stand .\"' EXIT",
    "trap 'if true; then grep -r stand .; fi' EXIT",
    "trap 'f() { grep -r stand .; }; f' EXIT",
    "trap \"trap 'grep -r stand .' EXIT\" DEBUG; true",
    "cd docs; trap 'grep -r stand .' EXIT; cd ..",
    "cd docs; trap 'grep -r stand .' DEBUG; cd ..; true",
    "cd docs; trap 'grep -r stand .' USR1; cd ..; kill -USR1 $$",
    "trap 'grep -r stand .' DEBUG; cd docs; cd ..",
    # ... which may start with the `-` a command may have before it
    "trap '- grep -r stand .' EXIT",
    "trap -- '- grep -r stand .' EXIT",
    f"trap '- xargs cat <<< {_NOTE}' EXIT",
    "trap '- find . -name n.md -exec cat {} +' EXIT",
    f"trap '- {_CAT}' EXIT",
    f"trap -- '- {_CAT}' EXIT",
    f'trap "- {_CAT}" 0',
    f"trap '- eval \"{_CAT}\"' EXIT",
    # a line continued at the test's edge, where the shell takes the backslash and the newline out
    "eval 'if [[ -n x \\\n]] grep -r stand .'",
    "eval 'if [[ -n x ]]\\\n grep -r stand .'",
    "eval 'if [[ \\\n(-n x)]] grep -r stand .'",
    "eval 'if [[ -n x ]\\\n] grep -r stand .'",
    "eval 'if [\\\n[ -n x ]] grep -r stand .'",
    "eval 'if [[\\\n -n x ]] grep -r stand .'",
    "eval 'if [[ -n x ]] 2>\\\n /dev/null grep -r stand .'",
    "eval 'echo a # [[ \\\nif [[ -n x \\\n]] grep -r stand .'",
    f"eval 'if [[ -n x \\\n]] xargs cat <<< {_NOTE}'",
    f"eval 'if [[ -n x ]]\\\n xargs cat <<< {_NOTE}'",
    "zsh -c 'if [[ -n x \\\n]] grep -r stand .'",
    "trap 'if [[ -n x \\\n]] grep -r stand .' EXIT",
    "trap 'if [[ -n x ]]\\\n grep -r stand .' EXIT",
    'if [[ -n "$(echo "it\'s")" \\\n]] grep -r stand .',
    'echo "$(echo "it\'s")"; if [[ -n x \\\n]] grep -r stand .',
    f"if [[ -n x \\\n]] {_CAT}",
    f"if [[ -n x ]]\\\n {_CAT}",
    # ... in the middle of its `[[` or `]]`, too
    f"eval 'if [\\\n[ -n x ]] {_CAT}'",
    f"zsh -fc 'if [\\\n[ -n x ]] {_CAT}'",
    f"trap 'if [\\\n[ -n x ]] {_CAT}' EXIT",
    f"eval 'if [[ -n x ]\\\n] {_CAT}; echo ]]'",
    f'echo "$(echo "it\'s")"; if [\\\n[ -n x ]] {_CAT}',
    f"if [\\\n[ -n x ]\\\n] {_CAT}",
    f"eval 'ca\\\nt {_NOTE}'",
    "eval 'cat knowledge-base/pro\\\njects/n.md'",
    # ... and after a backslash, which escapes nothing past the line it continues
    f"echo a\\\\\\\n; {_CAT}",
    f"echo a\\\\\\\n| {_CAT}",
    f"echo a\\\\\\\n\n{_CAT}",
    f"echo a\\\\\\\\\\\n; {_CAT}",
    f"eval 'echo a\\\\\\\n; {_CAT}'",
    f"zsh -fc 'echo a\\\\\\\n; {_CAT}'",
    f"eval 'if [[ -n a\\\\\\\n\n]] {_CAT}; echo ]]'",
    f"true;\\\\\n {_CAT}",
    f"(echo a) |\\\\\n {_CAT}",
    # The same in the code `eval` or a shell runs: six backslashes in single quotes, or twelve in double, end the line.
    *(f"{lead} 'true{op}{_B * 6}\n {_CAT}'{end}" for lead, end in _RUNNERS for op in (";", " |", " &&")),
    *(f'{lead} "true{op}{_B * 12}\n {_CAT}"{end}' for lead, end in _RUNNERS for op in (";", " |", " &&")),
    f"eval 'false ||{_B * 6}\n {_CAT}'",
    f"eval 'true;{_B * 10}\n {_CAT}'",
    f"eval 'true;{_B * 14}\n {_CAT}'",
    # arithmetic, which main already ended where it closes
    f"if (( 1 )) {_CAT}",
    f"while ((1)) {{ {_CAT}; break }}",
    f"if (( 0 )) {{ : }} elif (( 1 || 0 )) {_CAT}",
    f"if (( 1 )) eval '{_CAT}'",
]

# Where the test ends is in doubt: refused, whatever follows.
IN_DOUBT = [
    f"if [[ x == [)](a ]] b) || -n x ]] {_CAT}",
    f"if [[ x == (a[)] ]] b) || -n x ]] {_CAT}",
    f"[[ -n x ; {_CAT}",
    f"if [[ -n x ]] ]] {_CAT}",
    f"if [[ -n x ]] >`echo docs/o` {_CAT}",
    f"if [[ -n x ]] > ${{a:-${{b}} c}} {_CAT}",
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
    "if [[ -n x ]] &> >(cat) rm .git/hooks/pre-commit",
    "eval 'if [\\\n[ -n x ]] rm .git/hooks/pre-commit'",
    "zsh -c 'if [\\\n[ -n x ]] rm .git/hooks/pre-commit'",
    "eval 'if [[ -n x ]\\\n] rm .git/hooks/pre-commit; echo ]]'",
    "eval 'if [[ -n x \\\n]] rm .git/hooks/pre-commit'",
    "trap 'if [\\\n[ -n x ]] rm .git/hooks/pre-commit' EXIT",
    "trap '- rm .git/hooks/pre-commit' EXIT",
    "trap -- '- rm .git/hooks/pre-commit' EXIT",
    "echo a\\\\\\\n; rm .git/hooks/pre-commit",
    "echo a\\\\\\\n| rm .git/hooks/pre-commit",
    "echo a\\\\\\\n\nrm .git/hooks/pre-commit",
    "eval 'echo a\\\\\\\n; rm .git/hooks/pre-commit'",
    *(f"{lead} 'true;{_B * 6}\n rm .git/hooks/pre-commit'{end}" for lead, end in _RUNNERS),
    *(f'{lead} "true;{_B * 12}\n rm .git/hooks/pre-commit"{end}' for lead, end in _RUNNERS),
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
    'echo "$(echo "it\'s")" && [[ -n x ]] && echo ok',
    "select t in yes no; do echo $t; break; done <<< 1",
    "select f in docs/a.md; do cat $f; break; done <<< 1",
    # ordinary traps
    "trap 'if [[ -n x ]]; then rm -f docs/o; fi' EXIT; echo ok",
    "trap 'rm -f docs/o' EXIT; ls docs",
    "trap 'echo \"failed at $LINENO\"' ERR; ls docs",
    "trap '' INT; trap - EXIT",
    "trap 'echo \"a; grep -r x .\"' EXIT",
    "trap 'grep -r x docs' EXIT; ls docs",
    "c='echo done'; trap \"$c\" EXIT; echo ok",
    "f() { trap 'rm -f docs/o' EXIT }; f",
    "trap '- rm -f docs/o' EXIT; ls docs",
    "trap -- - EXIT; trap -l; trap -p EXIT",
    "trap -- '- echo ok' EXIT",
    # lines continued around a test
    "if [[ -n x &&\\\n -n y ]]; then echo ok; fi",
    "[[ -n x ]] \\\n  && echo ok \\\n  || echo no",
    "[[ -n x ]] \\\n  2>/dev/null \\\n  && echo ok",
    "eval 'if [[ -n x \\\n]]; then echo ok; fi'",
    "eval 'if [[ -n x ]] \\\n; then echo ok; fi'",
    "eval 'if [\\\n[ -n x ]] echo ok'",
    "git log \\\n  --oneline \\\n  -3",
    "cat docs/\\\na.md; cd doc\\\ns; ls",
    "grep -n 'x \\\ny' docs/a.md",
    "ls docs \\\n  | head -2 # the first [[ \\\necho ok",
    # brackets that are no test
    "[[ (-n x)]] && echo ok",
    "[[ a ]] 2> >(cat) && echo ok",
    "[[ a ]] > >(tee docs/o) 2>&1; echo ok",
    'x="`date \\"+%F\\"`"; [[ -n "$x" ]] && echo ok',
    "eval 'if [[ -n x ]] echo ok'",
    "if [[ -n x ]] ls ~/*",
    "[[ a ]] && echo ]] b",
    "[[ a ]] && echo see ]] b",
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
    """A home with a vault at ``~/Vault`` holding a stand-in note at ``knowledge-base/projects/n.md``, and a
    stand-in key."""
    h = tmp_path / "home"
    v = h / "Vault"
    for rel in (_NOTE, "../.scout-secrets/new-key", "docs/a.md", "docs/b.txt", ".git/hooks/pre-commit", ".git/config"):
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
    for rel in (_NOTE, ".scout-secrets/new-key"):
        (tmp_path / rel).parent.mkdir(parents=True)
        (tmp_path / rel).write_text(_STAND_IN)
    (tmp_path / "docs").mkdir()
    assert _ZSH is not None
    done = subprocess.run(
        [_ZSH, "-f", "-c", f'{_RUN_SETOPTS}; eval "$1"', "zsh", command],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        errors="replace",  # an archive is not text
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
        # quotes as the shell nests them, and each here-document's body on its own
        ('a "$(b "c\'s")"; [[ x ]] d; e "\'"', 'a "$(b "c\'s")"; [[ x ]] ;d; e "\'"', False),
        ('[[ "$(b "]]")" ]] c', '[[ "$(b "]]")" ]] ;c', False),
        ("a <<'E'\n[[ b ]] c\nE\n[[ d ]] e", "a <<'E'\n[[ b ]] ;c\nE\n[[ d ]] ;e", False),
        ('a "`b \\"c\'s\\"`"; [[ x ]] d', 'a "`b \\"c\'s\\"`"; [[ x ]] ;d', False),
        # a process substitution of plain words is a redirect's target like any other
        ("[[ a ]] &> >(b) c", "[[ a ]] &> >(b) ;c", False),
        ("[[ a ]] 2> >(b) && c", "[[ a ]] 2> >(b) && c", False),
        # a `]]` that is part of a longer word, and one after a group
        ("[[ ${a}]] ]] b", "[[ ${a}]] ]] ;b", False),
        ("[[ a == (b)]] ]] c", "[[ a == (b)]] ]] ;c", False),
        ("[[ a\\ ]] ]] b", "[[ a\\ ]] ]] ;b", False),
        ("[[ a ]](b) ]] c", "[[ a ]](b) ]] ;c", False),
        ("[[ (a)]] b", "[[ (a)]] ;b", False),
        ("[[ a && ! (b)]] c", "[[ a && ! (b)]] ;c", False),
        # a line continued at the test's edge: the text keeps it, and the separator goes after one that follows
        ("[[ a \\\n]] b", "[[ a \\\n]] ;b", False),
        ("[[ a ]]\\\n b", "[[ a ]]\\\n ;b", False),
        ("[[ a ]] \\\n\\\nb \\\nc", "[[ a ]] \\\n\\\n;b \\\nc", False),
        ("[\\\n[ a ]\\\n] b", "[\\\n[ a ]\\\n] ;b", False),
        ("[[ \\\n(a)]] b", "[[ \\\n(a)]] ;b", False),
        ("[[ a ]] 2>\\\n x \\\nb", "[[ a ]] 2>\\\n x \\\n;b", False),
        ("[[ a ]] \\\n&& b", "[[ a ]] \\\n&& b", False),
        ("[[ a \\\\\n]] b", "[[ a \\\\\n]] ;b", False),  # an escaped backslash continues nothing
        ("[[ '\\\n' ]] b", "[[ '\\\n' ]] ;b", False),
        # ... but not in a comment, which ends with its line
        ("# a \\\n[[ b ]] c", "# a \\\n[[ b ]] ;c", False),
        ("a \\\nb # [[ \\\n# \\\\\\\n[[ c \\\n]] d", "a \\\nb # [[ \\\n# \\\\\\\n[[ c \\\n]] ;d", False),
        ("a\\\n#b; \\\n[[ c ]] d", "a\\\n#b; \\\n[[ c ]] ;d", False),
        ("a\\ #b \\\n; [[ c ]] d", "a\\ #b \\\n; [[ c ]] ;d", False),
        # words that are no test's
        ("echo ]] b", "echo ]] b", False),
        ("[[ a ]] && echo ]] b", "[[ a ]] && echo ]] b", False),
        ("echo '[[ a ]] b'", "echo '[[ a ]] b'", False),
        ('echo "[[ a ]] b"', 'echo "[[ a ]] b"', False),
        ("ls [[:alpha:]]* b", "ls [[:alpha:]]* b", False),
        # in doubt: inside what the test opened, redirects that don't read, and a `[[` left open
        ("[[ x == (a ]] b) ]] c", "[[ x == (a ]] ;b) ]] ;c", True),
        ("[[ a ]] > $(b c) d", "[[ a ]] ;> $(b c) d", True),
        ("[[ a ]] &> >(b $c) d", "[[ a ]] ;&> >(b $c) d", True),
        ("[[ a ]] > >(case b in b) c", "[[ a ]] ;> >(case b in b) c", True),
        ("[[ a ]]; ]] b", "[[ a ]]; ]] b", True),
        ("[[ a ]] ]] b", "[[ a ]] ;]] b", True),
        ("[[ a ; b", "[[ a ; b", True),
        ("[[ a ${b #c ]] d\n[[ e ]]", "[[ a ${b #c ]] d\n[[ e ]]", True),
        ('[[ a "$(b ]] c\n[[ e ]]', '[[ a "$(b ]] ;c\n[[ e ]]', True),
    ],
)
def test_a_test_is_followed_by_a_separator(command: str, written: str, in_doubt: bool) -> None:
    assert live_run.zsh_ended_tests(command) == (written, in_doubt)


@pytest.mark.parametrize(
    ("command", "joined"),
    [
        ("[\\\n[ a ]]", "[[ a ]]"),
        ("ca\\\nt x", "cat x"),
        ("a\\\\\\\n; b", "a\\\\ ; b"),
        ("a;\\\\\n b", "a;\\\\ \n b"),
        ("e 'a\\\\\nb'", "e 'a\\\\\nb'"),
        (f"e 'a{_B * 6}\nb'", f"e 'a{_B * 4}\nb'"),
        (f"e 'a{_B * 5}\nb'", f"e 'a{_B * 4} b'"),
        ("a\nb", "a\nb"),
    ],
)
def test_a_continued_line_is_joined(command: str, joined: str) -> None:
    assert live_run._joined_lines(command) == joined


@pytest.mark.parametrize("end", ["\n", " x"])
def test_a_run_of_backslashes_is_read_once(end: str) -> None:
    """Only the run's first backslash starts a match, with a line end after it or not, so a long run is read through
    once and not again from each backslash in it."""
    text = "echo a" + _B * 500 + end
    run = re.compile(live_run._LINE_END_RUN.pattern.removesuffix(r"\n"))
    assert [i for i in range(len(text)) if run.match(text, i)] == [len("echo a")]


def test_finding_the_tests_is_linear() -> None:
    """One pass: four times the text takes about four times as long, not sixteen. The bound is the growth, not a
    clock: a shared CI runner is several times slower than a laptop."""

    def seconds(text: str) -> float:
        best = float("inf")
        for _ in range(3):
            started = time.perf_counter()
            live_run.zsh_ended_tests(text)
            best = min(best, time.perf_counter() - started)
        return best

    shapes = [
        lambda n: "[[ a ]] b; " * n,
        lambda n: "[[ a ]] >x >y b; " * n,
        lambda n: "[[ ( a " * n,
        lambda n: "[[ a ]] " + ">x " * n,
        lambda n: "[[ a " + "(" * n + "`" * n,
        lambda n: '[[ a "$(' * n,
        lambda n: "case x in " * n + "[[ a ]] b",
        lambda n: "[[ " + "(" * n + "a" + ")" * n + "]] b",
        lambda n: "echo ]] " * n + "[[ a ]] b",
        lambda n: "[[ a \\\n]] \\\nb; " * n,
        lambda n: "[[ a ]]" + "\\\n" * n + " b",
    ]
    for shape in shapes:
        small, large = seconds(shape(2000)), seconds(shape(8000))
        assert large < 8 * small + 0.05, (shape(1), small, large)


def test_each_text_is_read_for_arithmetic_once(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every segment asks what every text of the command says about arithmetic: reading them anew each time made a
    long run of tests with commands straight after them quadratic."""
    read: list[str] = []
    facts = live_run._arith_facts
    monkeypatch.setattr(live_run, "_arith_facts", lambda text: read.append(text) or facts(text))
    assert _run(home, "if [[ a ]] echo b; " * 40) is None
    assert 0 < len(read) < 10


def test_what_a_text_says_is_not_kept_for_the_next_command(home: Path) -> None:
    """Nor for the same text once the command has redefined a program whose output it trusts."""
    text = "n=$(cut -c1 docs/a.md | wc -l); (( n ))"
    assert _run(home, text) is None
    assert any(text in known for known, _redefined in live_run._STATE["arith_facts"])
    assert _run(home, "echo ok") is None
    assert not any(text in known for known, _redefined in live_run._STATE["arith_facts"])
    assert len({redefined for _known, redefined in live_run._STATE["arith_facts"]}) == 1
    live_run._STATE["redefined"] = frozenset()
    trusted = live_run._known_arith_facts(text)
    live_run._STATE["redefined"] = frozenset({"wc"})
    assert live_run._known_arith_facts(text) != trusted
