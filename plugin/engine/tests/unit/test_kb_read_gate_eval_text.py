"""A value expanded into the code ``eval`` or a nested shell parses is denied when it may hold code.

The outer shell expands ``$v`` in ``eval "echo $v"`` and ``bash -c "echo $v"`` before the program is parsed, so
``v='$(cat <KB glob>)'; eval "echo $v"`` runs the ``cat`` while its text sits in single quotes, where the gate reads
it as data, and with a glob for the path no KB name is in the text either (found in a review of #1017). The same
holds for a value the gate can't read at all (``read`` input, a command's output, ``$'…'``, a positional parameter)
and for a command's output pasted straight into the program (``eval "echo $(cat f)"``). So the gate denies a command
in which such an expansion reaches ``eval``'s words, a shell's ``-c`` program (behind ``env``, ``timeout``,
``find -exec`` or ``xargs`` too), ``trap``'s command or ``emulate -c``'s code, unquoted or in double quotes, by name
or through another variable's value. A single-quoted program, an escaped ``\\$v``, a value passed as an argument
(``bash -c '…' _ "$v"``) and literal values keep passing.

Synthetic vault and HOME only, through the whole hook (:func:`scout.hooks.kb_read_gate.run`), and through the shell
pre-filter, which must hand each of these to Python.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from scout.hooks import kb_read_gate as gate
from scout.kb import live_run
from tests.unit.test_hooks_kb_read_gate import RUN, _denied, _payload

PREFILTER = Path(__file__).resolve().parents[3] / "hooks" / "prefilter.sh"
NOTE = "knowledge-base/people/priya.md"
GLOB = "k*/p*/priya.md"  # the note, spelled with no KB name in it
READ = f"cat {GLOB} >&2"
HIDE = f"v='$({READ})'; "  # a value holding a substitution, in single quotes: data to the gate


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A home with a vault at ``~/Vault`` holding a KB note and two ordinary files."""
    h = tmp_path / "home"
    v = h / "Vault"
    for rel in (NOTE, "docs/a.md", "docs/b.md"):
        (v / rel).parent.mkdir(parents=True, exist_ok=True)
        (v / rel).write_text("x\n")
    (v / "scout-config.yaml").write_text("user: {}\n")
    monkeypatch.setenv("SCOUT_DATA_DIR", str(v))
    return h.resolve()


def _run(home: Path, command: str):
    out = gate.run(stdin=_payload("Bash", {"command": command}, home / "Vault"), env={**RUN, "HOME": str(home)})
    gate._PENDING_AUDIT.clear()
    return out


def _escape(command: str) -> str | None:
    return live_run.run_escape(command, kb_read=lambda _raw, _how: None, run_path="/usr/bin:/bin")


def _reaches_python(command: str) -> bool:
    """Whether the shell pre-filter sends a run's Bash ``command`` on to Python (here a stand-in that says so)."""
    payload = json.dumps({"cwd": "/tmp/Vault", "tool_name": "Bash", "tool_input": {"command": command}})
    res = subprocess.run(
        ["/bin/sh", str(PREFILTER), "kb-read-gate", "/bin/sh", "-c", "/bin/cat >/dev/null; echo python"],
        input=payload,
        env={"PATH": "/usr/bin:/bin", "SCOUT_MODE": "research"},
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert res.returncode == 200, res.stderr  # `verdict 0`: the hooks.json entry exits 0 for it
    return res.stdout.strip() == "python"


# ----- a value that may hold code, expanded into code the shell parses again ------------------------------------

SINKS = [
    # the review's forms
    f'{HIDE}eval "echo $v"',
    f'{HIDE}eval echo "$v"',
    f"{HIDE}eval echo $v",
    f'{HIDE}bash -c "echo $v"',
    f'{HIDE}sh -c "echo $v"',
    f'{HIDE}zsh -c "echo $v"',
    f'{HIDE}dash -c "echo $v"',
    f'{HIDE}ksh -c "echo $v"',
    # other spellings of the value
    f"v='`{READ}`'; eval \"echo $v\"",
    f"v='<(cat {GLOB})'; eval \"cat $v\"",  # a process substitution
    f'v="\\$({READ})"; eval "echo $v"',
    f"v='$('; eval \"echo $v {READ})\"",  # a value that joins into a substitution with the text after it
    f'p=\'$\'; v="${{p}}({READ})"; eval "echo $v"',  # through a plain reference to another value
    f'{HIDE}w=$v; eval "echo $w"',
    f'{HIDE}w="pre $v"; bash -c "echo $w"',
    f"for v in '$({READ})'; do eval \"echo $v\"; done",
    f"v=('$({READ})'); eval \"echo $v\"",
    f"v=x; v+='$({READ})'; eval \"echo $v\"",
    # other spellings of the expansion
    f'{HIDE}eval "echo ${{v}}"',
    f'{HIDE}eval "echo ${{v:-x}}"',
    f'{HIDE}eval "echo ${{v%x}}"',
    f'{HIDE}eval "x=\\"$v\\""',  # eval parses `x="$(…)"`, which runs it
    f'{HIDE}eval "echo $v" 2>/dev/null',
    f'{HIDE}eval "echo $v" >&2',
    f'{HIDE}if eval "echo $v"; then :; fi',
    f'{HIDE}true && eval "echo $v"',
    f'{HIDE}{{ eval "echo $v"; }}',
    f'{HIDE}x=$(eval "echo $v")',  # in a command substitution
    # a value the gate can't read
    'read -r v < docs/a.md; eval "echo $v"',
    'read -r < docs/a.md; eval "echo $REPLY"',
    'while read -r line; do eval "echo $line"; done < docs/a.md',
    'v=$(cat docs/a.md); bash -c "echo $v"',
    'v="$(cat docs/a.md)"; eval "echo $v"',
    f"printf -v v '%s' '$({READ})'; eval \"echo $v\"",
    f"v=$'\\x24(cat {GLOB} >&2)'; eval \"echo $v\"",
    # a command's output, an ANSI-C string or a positional parameter put straight into the program
    'eval "echo $(cat docs/a.md)"',
    'eval "echo `cat docs/a.md`"',
    'bash -c "echo $(cat docs/a.md)"',
    f"date() {{ echo '$({READ})'; }}; eval \"echo $(date +%s)\"",  # a "number" from the command's own function
    f"set --'$({READ})'; eval \"echo $1\"",
    'eval "echo $@"',
    # a shell's -c behind a wrapper or with options, eval behind a prefix, trap's and emulate's code
    f'{HIDE}env bash -c "echo $v"',
    f'{HIDE}timeout 5 bash -c "echo $v"',
    f'{HIDE}command eval "echo $v"',
    f'{HIDE}builtin eval "echo $v"',
    f'{HIDE}find docs -name a.md -exec sh -c "echo $v" \\;',
    f'{HIDE}xargs sh -c "echo $v" < /dev/null',
    f'{HIDE}bash -lc "echo $v"',
    f'{HIDE}bash -o pipefail -c "echo $v"',
    f'{HIDE}/bin/bash -c "echo $v"',
    f'{HIDE}trap "echo $v" EXIT',
    f'{HIDE}emulate sh -c "echo $v"',
    # nested: an outer shell's expansion into an inner shell's program, and an inner eval of an exported value
    f'{HIDE}bash -c "bash -c \\"echo $v\\""',
    f"export {HIDE}zsh -c 'eval \"echo $v\"'",
    f"export {HIDE}bash -c 'bash -c \"echo $v\"'",
    f"{HIDE}eval 'eval \"echo $v\"'",
    # review round 1 of #1020. A1: a value needs no `$` to hold code
    f"v='; {READ}'; eval \"echo $v\"",
    f"v='; {READ}'; bash -c \"echo $v\"",
    f"v='| {READ}'; eval \"echo $v\"",
    f"v='&& {READ}'; eval \"echo $v\"",
    f"v='x\n{READ}'; eval \"echo $v\"",
    # A2: a file name the run controls, through a glob
    'for f in docs/*; do eval "echo $f"; done',
    'a=(docs/*); eval "echo $a"',
    'a=(docs/*); for f in "${a[@]}"; do eval "echo $f"; done',
    # A3: variables the shell keeps, which a folder name the run made can set
    'eval "echo $PWD"',
    'bash -c "cd $PWD && make"',
    'eval "echo $OLDPWD"',
    'eval "echo $DIRSTACK"',
    'eval "echo $dirstack"',
    # A4/A5: a head word or shell option the gate can't read
    f'c=eval; {HIDE}$c "echo $v"',
    f'c=eval; {HIDE}${{c}} "echo $v"',
    f"{HIDE}$'eval' \"echo $v\"",
    f's=bash; {HIDE}$s -c "echo $v"',
    f"{HIDE}bash $'-c' \"echo $v\"",
    f"{HIDE}bash $'\\x2dc' \"echo $v\"",
    f'{HIDE}./mysh -c "echo $v"',
    # A6-A8: redirections and words before eval
    f'{HIDE}>|/dev/null eval "echo $v"',
    f'{HIDE}2>/dev/null eval "echo $v"',
    f'{HIDE}time -p eval "echo $v"',
    f'{HIDE}coproc eval "echo $v"',
    f'{HIDE}exec -a x eval "echo $v"',
    f'{HIDE}function f {{ eval "echo $v"; }}; f',
    # A9: `for v;` walks the positional parameters
    f"set -- '$({READ})'; for v; do eval \"echo $v\"; done",
    # A10: zsh's array and assigning expansions
    f"set -A v '$({READ})'; eval \"echo $v\"",
    f": ${{(A)v::='$({READ})'}}; eval \"echo $v\"",
    # A11/A12: indirection and expansions that decode a value
    f'x=v; {HIDE}eval "echo ${{(P)x}}"',
    f"v='\\x24({READ})'; eval \"echo ${{(g::)v}}\"",
    f"v='\\x24({READ})'; eval \"echo ${{v@E}}\"",
    # A13: a template and a value that join into a substitution
    f"a='('; eval \"echo \\$$a {READ})\"",
    f'v=x; eval "echo ${{v//x/\\$}}({READ})"',
    f'eval "echo ${{u:-\\$}}({READ})"',
    # A14: shells that run their stdin
    f'{HIDE}bash <<< "echo $v"',
    f"{HIDE}sh <<EOF\necho $v\nEOF",
    f'{HIDE}echo "echo $v" | sh',
    f'{HIDE}echo "echo $v" | bash -s',
    f'{HIDE}echo "echo $v" | sh /dev/fd/0',
    f'{HIDE}echo "echo $v" | bash -i',
    f"{HIDE}printf '%s\\n' \"echo $v\" | zsh -i",
    f'{HIDE}bash <(echo "echo $v")',
    f'{HIDE}bash < <(echo "echo $v")',
    f'{HIDE}source <(echo "echo $v")',
    f'{HIDE}. /dev/stdin <<< "echo $v"',
    # A15: env -S puts a value into the command it splits out
    f"export {HIDE}env -S 'sh -c \"echo ${{v}}\"'",
    # R1 (review round 2): `((` that doesn't close as arithmetic is nested subshells, whose commands run
    f"v='; {READ}'; ((eval \"echo $v\") )",
    f"v='; {READ}'; if ((eval \"echo $v\") ); then :; fi",
    # R2: an unquoted glob in a word the shell parses again puts in file names a run may have made
    "eval echo docs/*",
    "eval 'echo' docs/?.md",
    "eval echo docs/[ab].md",
    "echo echo docs/* | sh",
    "eval echo $((1*2)) docs/*",  # the glob is outside the arithmetic
    "eval echo $((x)) k*/p*",
    f"v='; {READ}'; echo $((eval \"echo $v\") )",  # a `$((` that isn't arithmetic is a substitution of a subshell
    # R3: find, xargs and parallel put a file name or input line in place of `{}` (or -I's string) in a -c program
    "find docs -type f -exec sh -c 'echo {}' \\;",
    'find docs -type f -exec bash -c "echo {}" \\;',
    "find docs -execdir sh -c 'cat {}' +",
    "parallel sh -c 'echo {}' ::: docs/a.md",
    # a coprocess that is a shell or an interpreter runs what the command writes to it (review of #1017)
    f"coproc bash; print -p '{READ}'",
    "coproc (sh)",
    "coproc python3",
    # a shell's operand that may split into `-c` and a program, or a quoted one that may be `-c`
    "f=$(ls docs | head -1); bash $f",
    # round 3, 1: `"$f"` may be `-c` or `-s`, so a literal program after it, or code on its stdin, runs
    f"f=docs/x.sh; unset f; : ${{f:=-c}}; bash \"$f\" '{READ}'",
    'f=-s; bash "$f"',
    # 2: `{}` spelled with quotes or a backslash is `{}` to find; an expansion may make one (`{$e}`)
    "find docs -name '*.md' -exec sh -c 'echo {''}' \\;",
    'find docs -name \'*.md\' -exec sh -c "echo {""}" \\;',
    "find docs -name '*.md' -exec sh -c echo\\ {\\} \\;",
    'e=; find docs -exec sh -c "echo {$e}" \\;',
    # 3: an echo or printf the command redefines prints what it likes into xargs
    "echo() { ls docs; }; echo a | xargs -I{} sh -c 'echo {}'",
    "printf() { ls docs; }; printf a | xargs -I{} sh -c 'echo {}'",
    "function echo { ls docs; }; echo a | xargs -I{} sh -c 'echo {}'",
    # 4: zsh's extended globs and alternation, bash's extglob
    "setopt extendedglob; eval echo docs/^a.md",
    "setopt EXTENDED_GLOB; eval echo docs/a#.md",
    "set -o extendedglob; eval echo docs/b~a.md",
    "o=extendedglob; setopt $o; eval echo docs/^a.md",
    "eval echo docs/(a|b).md",
    "eval echo docs/@(a|b).md",
    # 5: fd's -x and -X put a path in place of its placeholders
    "fd . docs -x sh -c 'echo {}'",
    "fd . docs --exec sh -c 'echo {/}'",
    "fd . docs -X sh -c 'echo {//}'",
    "fd . docs --exec-batch sh -c 'echo {.}'",
    "fdfind . docs -x sh -c 'echo {/.}'",
    "fd . docs -x sh -c 'echo {''}'",
    "fd . docs --exec=sh -c 'echo {}'",
    # round 4, 1: an operator after $HOME, $TMPDIR or a script variable may make `"$f"` be `-c`
    f"f=./x.sh; . ./s.sh; bash \"$f\" '{READ}'",  # a sourced file may set f to anything
    # 2: a stdin path is no script, and what a "$f" shell is fed stays judged even when f is one
    f'{HIDE}f=/dev/stdin; bash "$f" <<< "echo $v"',
    f'{HIDE}f=/dev/fd/0; bash "$f" <<< "echo $v"',
    f'{HIDE}f=/dev/stdin; zsh "$f" <<< "echo $v"',
    f'{HIDE}f=/dev/stdin; echo "echo $v" | bash "$f"',
    f'{HIDE}ln -s /dev/stdin x.sh; f=./x.sh; bash "$f" <<< "echo $v"',
    # 3: a shell or interpreter in `>(…)` runs what the command writes into it
    f'{HIDE}echo "echo $v" > >(sh)',
    f'{HIDE}echo "echo $v" | tee >(sh)',
    f'{HIDE}echo "echo $v" >> >(bash -s)',
    # smaller items: more code readers as a coprocess, parallel's other replacement strings
    "coproc ed; print -p '!cat k*/p*/priya.md'",
    "coproc vim -es; print -p ':!cat k*/p*/priya.md'",
    "parallel sh -c 'echo {1}' ::: docs/a.md",
    "parallel -I ,, sh -c 'echo ,,' ::: docs/a.md",
    # round 5, 1: HOME and TMPDIR are the run's own only when the command never sets them
    f'{HIDE}export TMPDIR=-c; f="$TMPDIR"; bash "$f" "echo $v"',
    # 2: zsh reads an option's name without underscores, in any case, or from a value, a file or the options array
    "setopt e_x_t_e_n_d_e_d_g_l_o_b; eval echo docs/^a.md",
    "options[e_xtendedglob]=on; eval echo docs/^a.md",
    "setopt `printf %s extendedglob`; eval echo docs/^a.md",
    ". ./opts.zsh; eval echo docs/^a.md",
    "ZDOTDIR=zd zsh -c 'eval echo docs/^a.md'",
    # 3: only echo, printf, cat or tee may write into a `>(…)` that reads code
    f'{HIDE}echo() {{ printf "echo %s" "$v"; }}; echo hi > >(sh)',
    # 4: zsh's `=(…)` names a file holding its output, which a shell runs
    f'{HIDE}bash =(echo "echo $v")',
    f'{HIDE}source =(echo "echo $v")',
    # 5: a coprocess prefix's option takes a value, so any word after it may be the program
    "coproc env -u HOME sh",
    "coproc timeout -s KILL 9 sh",
    # round 6, 2: a writer's own `<(…)` argument, which it copies into the reader
    # 3: zsh's options array assigned any way, and an option name built at run time after any `-o`/`+o`
    "k=extended; options+=([${k}glob]=on); eval echo docs/^a.md",
    "options=(extendedglob on); eval echo docs/^a.md",
    "set -A options extendedglob on; eval echo docs/^a.md",
    "typeset -A options; eval echo docs/^a.md",
    "o=extended; zsh -o ${o}glob -c 'eval echo docs/^a.md'",
    "o=extended; set -o ${o}glob; eval echo docs/^a.md",
    # round 7, 1: `setopt -m` (or a glob among setopt's words) matches option names, extendedglob among them
    "setopt -m 'e*dglob'; eval echo docs/^a.md",
    "setopt -m '*xtended*'; eval echo docs/^a.md",
    "setopt '*xtendedglob'; eval echo docs/^a.md",
    "unsetopt +m 'no*'; eval echo docs/^a.md",
]


@pytest.mark.parametrize("command", SINKS)
def test_a_value_expanded_into_code_is_denied(home: Path, command: str) -> None:
    reason = _denied(_run(home, command))
    assert "parses again" in reason, reason


@pytest.mark.parametrize("command", SINKS)
def test_run_escape_names_the_eval_text_form(command: str) -> None:
    assert _escape(command) == live_run.EVAL_TEXT_FORM


@pytest.mark.parametrize("command", SINKS)
def test_the_prefilter_hands_each_to_python(command: str) -> None:
    assert _reaches_python(command), command


# Denied by another rule of the hook already: the read rule, which decodes `$'…'`, fills in a function's or a nested
# shell's arguments and reads eval's text, then reads the note they name; or a rule that judges what the command
# writes or pipes. The walk names this form for them too.
ALREADY_DENIED = [
    f"coproc bash; echo '{READ}' >&\"${{COPROC[1]}}\"",  # a coprocess shell; the write rule denies its fd first
    f"coproc NAME {{ bash; }}; echo '{READ}' >&\"${{NAME[1]}}\"",
    "echo 'docs/x$(cat k*/p*/priya.md >&2)' | xargs -I{} sh -c 'echo {}'",  # R3: xargs input that isn't literal
    "git ls-files | xargs -I{} sh -c 'echo {}'",  # R3: xargs' -I string in the program; the write rule denies first
    "ls docs | xargs -I % sh -c 'echo %'",
    "ls docs | xargs --replace=@@ bash -c 'echo @@'",
    f"touch 'docs/x$({READ})'; for f in docs/*; do bash -c \"echo $f\"; done",  # a file name from a glob
    f'{HIDE}{{ echo "echo $v"; }} | sh',  # a compound command's output
    f'{HIDE}echo "echo $v" | tee /dev/null | sh',  # through a command between
    f"eval echo $'\\x24(cat {GLOB} >&2)'",
    f"f() {{ eval \"echo $1\"; }}; f '$({READ})'",
    f"bash -c 'eval \"echo $1\"' _ '$({READ})'",  # the nested shell's eval of its own argument
    f'eval \'date() {{ echo "\\$({READ})"; }}\'; eval "echo $(date +%s)"',  # a "number" from a function eval defines
    # round 4: the write rule denies these first (a pipe into `>(…)`, parallel writing through its program)
    f'{HIDE}echo "echo $v" | tee >(cat | sh) >/dev/null',
    "parallel sh -c 'echo {.}' ::: docs/a.md",
    "parallel sh -c 'echo {= $_ =}' ::: docs/a.md",
]


@pytest.mark.parametrize("command", ALREADY_DENIED)
def test_the_forms_the_read_rule_denies_stay_denied(home: Path, command: str) -> None:
    _denied(_run(home, command))
    assert _escape(command) == live_run.EVAL_TEXT_FORM
    assert _reaches_python(command), command


# Denied before this check by another rule of the walk, under that rule's form: `for v do` over the positional
# parameters, and a `$` that joins a value into a substitution, are each a command word the gate can't read.
DENIED_FIRST = [
    f"set -- '$({READ})'; for v do eval \"echo $v\"; done",
    f"a=; eval '$'\"$a\"'({READ})'",
    # round 5: the HOME rule denies these first (a run doesn't set or unset HOME)
    f"HOME=-c; f=${{HOME}}; bash \"$f\" '{READ}'",
    f'{HIDE}echo "echo $v" > >(env -u HOME sh)',
    # the shell's option reading (#1035) reads `"$f"` before a program as its options first: with the value the
    # command gave it (`-c`), or as an expansion it can't read
    f'v=\'{READ}\'; f=-c; bash "$f" "$v"',
    f"f=$(printf %s -c); bash \"$f\" '{READ}'",
    f"bash \"$1\" '{READ}'",
    f'{HIDE}f=${{HOME:+-c}}; bash "$f" "echo $v"',
    f"f=${{TMPDIR:+-c}}; bash \"$f\" '{READ}'",
    f"f=${{HOME:0:0}}-c; bash \"$f\" '{READ}'",
    f"f=${{HOME/*/-c}}; bash \"$f\" '{READ}'",
    f"g=./-c; f=${{g:2}}; bash \"$f\" '{READ}'",
    # the same, where the value it gives (`-c`, `-s`, `/dev/stdin`) or a decoded script (`sh =(print …)`) lets the
    # gate read the program the KB read is in: that read is denied first
    f"f=-c; bash \"$f\" '{READ}'",
    f"f=-c; bash -x \"$f\" '{READ}'",
    f"f=-c; zsh \"$f\" '{READ}'",
    f"f=-c; sh \"${{f}}\" '{READ}'",
    f"f=-s; bash \"$f\" <<< '{READ}'",
    f"f=-s; echo '{READ}' | bash \"$f\"",
    f"for f in -c; do bash \"$f\" '{READ}'; done",
    f"g=./x; f=${{g:+-c}}; bash \"$f\" '{READ}'",
    f"g=./x-c; f=${{g#./x}}; bash \"$f\" '{READ}'",
    f"TMPDIR=-c; f=$TMPDIR; bash \"$f\" '{READ}'",
    f'{HIDE}sh =(print -r -- "echo $v")',
    f"f=/dev/stdin; bash \"$f\" <<< '{READ}'",
    # the write gate (`>(…)` given a value it can't resolve) or a built program (`> >(python3)`, its program text
    # piped in since #1034) denies these first
    f'{HIDE}{{ echo "echo $v"; }} > >(bash)',
    f'{HIDE}exec 3> >(sh); echo "echo $v" >&3',
    f'{HIDE}echo "print($v)" > >(python3)',
    f'{HIDE}g() {{ echo "echo $v"; }}; g > >(sh)',
    f"{HIDE}eval 'echo \"echo $v\"' > >(sh)",
    f"{HIDE}export v; printenv v > >(sh)",
    f"{HIDE}set > >(sh)",
    f'{HIDE}cat <(echo "echo $v") > >(sh)',
    f'{HIDE}cat <(echo "echo $v") | tee >(sh)',
]


@pytest.mark.parametrize("command", DENIED_FIRST)
def test_the_forms_another_rule_denies_first_stay_denied(home: Path, command: str) -> None:
    _denied(_run(home, command))
    assert _escape(command) is not None
    assert _reaches_python(command), command


# What a command writes into a `>(…)` that runs code is that reader's input, as if piped: `W > >(R)` and
# `W | tee >(R)` are walked as `W | R`, so literal or encoded text (octal, `\x24`) is read as the program it is, and
# the read rule denies the note it names (round 6, 1).
OCTAL = "".join(f"\\{ord(c):03o}" for c in "cat")
PIPED_INTO = [
    f"printf '{READ}\\n' > >(sh)",
    f"echo '{READ}' | tee >(bash)",
    f"echo '{READ}' | tee >(bash) >/dev/null",
    f"printf '{OCTAL} {GLOB} >&2\\n' > >(sh)",
    f"printf '{OCTAL} {GLOB} >&2\\n' | tee >(sh) >/dev/null",
    f"echo -e '\\x24(cat {GLOB} >&2)' > >(sh)",
    f"echo '{READ}' 2> /dev/null > >(bash)",
]


@pytest.mark.parametrize("command", PIPED_INTO)
def test_what_is_written_into_a_procsub_shell_is_read_as_its_program(home: Path, command: str) -> None:
    assert "knowledge-base" in _denied(_run(home, command))
    kb = lambda raw, _how: live_run.KB_READ if raw == GLOB else None  # noqa: E731
    assert live_run.run_escape(command, kb_read=kb, run_path="/usr/bin:/bin") == live_run.KB_READ
    assert _reaches_python(command), command


def test_a_procsub_reader_is_walked_as_one_braced_command() -> None:
    """`W > >(true; sh)` is walked as `W | { true; sh }`, never `W | true; sh`: the reader stays one command, as it is
    in the `>(…)`, so the walk judges it as it judges `W | { …; }` (round 7, 2)."""
    assert live_run._procsub_pipes("printf x > >(true; sh)") == ["printf x  | { true; sh\n}"]
    assert live_run._procsub_pipes("echo x | tee >(sh) >/dev/null") == ["echo x | { sh\n}"]
    # A reader of one command is still found as the pipe's shell, through the braces.
    piped = f"printf '{READ}\\n' > >(sh; true)"
    kb = lambda raw, _how: live_run.KB_READ if raw == GLOB else None  # noqa: E731
    assert live_run.run_escape(piped, kb_read=kb, run_path="/usr/bin:/bin") == live_run.KB_READ


# ----- programs given as literals, values passed as data, and values that hold no code --------------------------

ALLOWED = [
    "bash -c 'echo hi'",
    "bash -c 'cd docs && ls'",
    "sh -c 'for f in docs/*; do wc -l \"$f\"; done'",
    "zsh -c 'print -l docs/*'",
    "sh -c 'echo \"$1\"' _ hello",
    "eval 'echo hi'",
    'eval "echo hi"',
    "eval echo hi",
    "trap 'rm -f /tmp/x.$$' EXIT",
    # a value that may hold code, kept data: single-quoted or escaped in the program, or passed as an argument
    f"{HIDE}bash -c 'echo \"$v\"'",
    f"{HIDE}eval 'echo \"$v\"'",
    f"{HIDE}eval echo \\$v",
    f'{HIDE}eval "echo \\$v"',
    f'{HIDE}bash -c \'echo "$1"\' _ "$v"',
    f'{HIDE}echo "$v"',
    f'{HIDE}printf "%s\\n" "$v"',
    # values that hold no code, expanded into the program
    'v=hello; eval "echo $v"',
    'v=docs; bash -c "ls $v"',
    'bash -c "cd $HOME && ls"',
    'd="$HOME/docs"; bash -c "ls $d"',
    'n=$(wc -l < docs/a.md); eval "echo $n"',
    'eval "echo $(date +%s)"',
    'eval "echo $((1 + 2))"',
    'bash -c "exit $?"',
    'for f in a.md b.md; do bash -c "wc -l docs/$f"; done',
    'n=3; for f in a.md b.md; do eval "echo $f $n"; done',
    "bash <<'EOF'\necho $v\nEOF",
    "d=docs; bash <<EOF\nls $d\nEOF",
    'd=docs; echo "ls $d" | sh',
    "time -p ls docs",
    'eval "echo $USER $TMPDIR"',
    # a test's and arithmetic's `<` and `||` are no redirection or list; a wrapper's body is judged per call
    'd=a; C=b; if [[ "$d" < "$C" || "$d" == "$C" ]]; then echo y; fi',
    "x=1; (( $x < 2 )) && echo y",
    'run(){ c=$1; shift; "$c" "$@"; }; run ls docs',
    # no sink at all
    "msg='fix `x` in docs'; printf '%s\\n' \"$msg\"",
    "grep -c eval docs/a.md",
    "v='$(pwd)'; grep -n bash docs/a.md",
    # arithmetic, a quoted glob, `{}` passed as an argument, and a script's path (a script file is #840's)
    "((i++)); echo $i",
    # arithmetic never globs: `*`, `?` and `[ ]` in `$(( ))` and `(( ))` are operators (replay of round 3)
    "echo $(( $(date +%s) - 3*86400 ))",
    "x=$((a*b))",
    "echo $((2**10))",
    "(( n = n*2 ))",
    "echo $(( $(date +%s) % 60 ))",
    "n=$(( $(git rev-list --count HEAD) * 2 ))",
    "(( n = $(wc -l < docs/a.md) + 1 ))",
    "eval 'echo docs/*'",
    "eval echo docs/\\*",
    "find docs -type f -exec sh -c 'wc -l \"$1\"' _ {} \\;",
    "find docs -name '*.md' -exec wc -l {} \\;",
    "ls docs | xargs -I{} wc -l {}",
    "echo docs/a.md | xargs -I{} sh -c 'wc -l {}'",  # xargs' input is literal text the gate reads
    "coproc { sleep 1; }",  # a coprocess that runs no code it is given
    's=build; f=$(ls docs/$s.* | head -1); case $f in *.md) bash "$f";; esac',
    'f=$(ls docs/*.md | head -1); bash "$f"',
    'for f in docs/*.sh; do bash "$f"; done',
    's=a; bash "docs/$s.sh"',
    "s=a; bash docs/$s.sh",
    # a `"$f"` operand that can only be a script's path takes arguments; an unknown one alone reads no code
    'f=docs/run.sh; bash "$f" --verbose',
    'f="$HOME/bin/x.sh"; bash "$f" a b',
    's=docs/x.sh; f="$s"; bash "$f" a',
    'for f in docs/*.sh; do bash "$f" a; done',
    'bash "$1"',
    # `{}` passed as an argument by fd; a tilde and an array aren't globs; a `(` that isn't glued
    "fd . docs -x wc -l {}",
    "fd . docs -x sh -c 'wc -l \"$1\"' _ {}",
    "eval echo ~/docs",
    "eval a=~/docs",
    "a=(1 2 3); eval 'echo ${a[@]}'",
    'x=$(( (3 + 4) * 2 )); eval "echo $x"',
    "git log --format='%h (%s)' | head",
    # round 4's false denies: `^`, `#` and `~` glob only under zsh's extendedglob; a `(` glued in another command
    "eval git show HEAD~1",
    "eval git log -1 HEAD^",
    "eval echo issue#12",
    "[[ $x =~ ^(a|b)$ ]] && bash -c 'echo hi'",
    "eval 'echo hi'; echo ${(j:,:)path}",
    "echo foo(bar); eval 'echo hi'",
    "coproc grep bash docs/a.md",  # coproc runs grep; `bash` is its argument
    'f=${HOME}/x.sh; bash "$f" a',
    'f=docs/x.sh; bash "$f" <<< "hello"',
    "echo hi > >(cat)",
    'echo "$v" | tee >(wc -l)',
    "parallel wc -l {} ::: docs/a.md",
    "parallel sh -c 'wc -l \"$1\"' _ {} ::: docs/a.md",
    # round 5: a run's own TMPDIR, literal text into a `>(…)` shell, zsh's `=(…)` as data
    'f=${TMPDIR}/x.sh; bash "$f" a',
    'echo "echo hi" > >(sh)',
    "printf 'echo %s\\n' hi | tee >(sh) >/dev/null",
    "g() { echo hi; }; g > >(cat)",
    "diff =(sort docs/a.md) =(sort docs/b.md)",
    # round 6: a `>(…)` that doesn't run code, and option values that are literal
    "tee >(gzip > docs.gz) < docs/a.md",
    "exec > >(tee run.log)",
    "git log > >(head -5)",
    "zsh -o extendedglob -c 'echo hi'",
    "set -o pipefail; eval 'echo hi'",
    # round 7: options that can't be extendedglob leave `^` literal
    "setopt nobeep; eval echo docs/^a.md",
    "set -o pipefail; eval echo docs/^a.md",
]


@pytest.mark.parametrize("command", ALLOWED)
def test_literal_programs_and_values_kept_data_stay_allowed(home: Path, command: str) -> None:
    assert _run(home, command) is None, command


@pytest.mark.parametrize("command", ALLOWED)
def test_run_escape_finds_nothing_in_them(command: str) -> None:
    assert _escape(command) is None, command


def test_the_deny_says_what_to_do_instead(home: Path) -> None:
    reason = _denied(_run(home, SINKS[0]))
    assert "single-quote" in reason.lower() and "argument" in reason
    assert GLOB not in reason and "priya" not in reason  # the form, never the command
