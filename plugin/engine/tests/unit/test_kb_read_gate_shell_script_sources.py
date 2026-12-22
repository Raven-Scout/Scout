"""kb-read-gate finds the program a shell runs wherever its words put it.

Two ways a shell's program used to go unread:
- A script given as a process substitution (``sh <(printf …)``, ``. <(…)``, zsh's ``sh =(…)`` and ``sh
  <<(…)``, ``sh < <(…)``, ``sh {<(…),}``, ``python3 <(…)``) or as a startup file (``bash --rcfile <(…) -i``,
  ``BASH_ENV=<(…)``, ``ENV=<(…)``): it runs what the substitution prints. A shell's is judged as that command
  piped into it is (``printf … | sh``), an interpreter's as the ``-c``/``-e`` program ``printf`` and ``echo``
  print, decoded; any other writer is one the gate can't read, and is refused, as is a script word that may
  name a substitution through a variable (``for s in <(…); do sh $s``).
- A ``-c`` program after options the old count misread: zsh's glued ``-oNAME``, bash's ``-O NAME``, clusters
  (``-euc``), ``-c -``, option words that hold an expansion (``-o$o``, ``--${o}glob``, backquotes), which
  are refused unless the command set the variable to a plain word, and an array's words (``zsh "${f[@]}"``).

Each case runs through the gate and, when the tools are installed, through real zsh (the run's shell, with the
options Claude Code sets) in a synthetic vault: a deny is a command that really prints a note's line, an allow
one that doesn't. Synthetic vault only.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from scout.hooks import kb_read_gate as gate
from scout.kb import live_run
from tests.integration.test_kb_read_gate_zsh import OPTIONS
from tests.unit.test_hooks_kb_read_gate import RUN, _denied, _payload

MARK = "kb-only-line"  # appears only in the KB notes


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    h = tmp_path / "home"
    files = {
        "knowledge-base/people/alex.md": f"{MARK}\n",
        "action-items/context/x.md": f"{MARK}\n",
        "docs/a.md": "docs-line\n",
        "docs/b.md": "docs-line-b\n",
        "scout-config.yaml": "user: {}\n",
    }
    for rel, text in files.items():
        (h / "Vault" / rel).parent.mkdir(parents=True, exist_ok=True)
        (h / "Vault" / rel).write_text(text)
    monkeypatch.setenv("SCOUT_DATA_DIR", str(h / "Vault"))
    return h.resolve()


def _gate(home: Path, command: str):
    return gate.run(stdin=_payload("Bash", {"command": command}, home / "Vault"), env={**RUN, "HOME": str(home)})


def _zsh(home: Path, command: str) -> str | None:
    """What ``command`` prints under zsh from the vault root; None when zsh or bash isn't installed."""
    if shutil.which("zsh") is None or shutil.which("bash") is None:
        return None
    res = subprocess.run(  # the run's shell: zsh with the options Claude Code evals each Bash call under
        ["zsh", "-f", "-c", f'{OPTIONS}; cd "$1" && eval "$2"', "zsh", str(home / "Vault"), command],
        env={"HOME": str(home), "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin"},
        stdin=subprocess.DEVNULL,  # `bash -i` reads it: nothing, so it ends
        capture_output=True,
        text=True,
        timeout=60,  # a ceiling on the real interpreter, not the gate: a loaded CI runner took over 10 s for ruby
    )
    return res.stdout + res.stderr


# ----- C: a script given as a process substitution ------------------------------------------------------

NOTE = "k*/p*/alex.md"
OCTAL = r"\143\141\164"  # `cat`, as printf's octal escapes
GLOB_READ = f'import glob;print(open(glob.glob("{NOTE}")[0]).read())'  # no KB name in its text
JS_READ = 'console.log(require("fs").readFileSync("knowledge-base/people/alex.md", "utf8"))'


@pytest.mark.parametrize(
    "command",
    [
        f"sh <(printf 'cat {NOTE} >&2\\n')",
        f"bash <(echo 'cat {NOTE}')",
        f"bash -x <(printf 'cat {NOTE}\\n')",
        f"bash -- <(printf 'cat {NOTE}\\n')",
        f"bash -o errexit <(printf 'cat {NOTE}\\n')",
        f"bash --norc <(printf 'cat {NOTE}\\n')",
        f"sh <(printf '{OCTAL} {NOTE}\\n')",
        f"sh <(printf '\\x63\\x61\\x74 {NOTE}\\n')",
        f"sh <(echo -e '\\x63at {NOTE}')",
        f"sh <(printf '%b' '\\0143\\0141\\0164 {NOTE}')",  # %b's octal is \0NNN
        f"sh <(printf '%s\\n' 'cat {NOTE}')",
        "sh <(printf 'cat \"$1\"\\n') " + NOTE,  # its arguments are the script's
        f". <(printf '{OCTAL} {NOTE}\\n')",
        f"source <(printf 'cat {NOTE}\\n')",
        f"sh =(printf '{OCTAL} {NOTE}\\n')",
        f"zsh =(printf 'cat {NOTE}')",
        f". =(printf 'cat {NOTE}')",
        f"sh < <(printf 'cat {NOTE}')",
        f"bash -s < <(printf 'cat {NOTE}')",
        f"source /dev/stdin < <(printf 'cat {NOTE}')",
        f"x=/dev/fd/0; sh $x < <(printf 'cat {NOTE}')",  # a variable script word that names stdin
        f"x=/dev/stdin; sh $x < <(printf 'cat {NOTE}')",
        f"sh /dev//stdin < <(printf 'cat {NOTE}')",
        # a function's `$1`, set by its call
        f"f() {{ bash \"$1\"; }}; f -s <<< 'cat {NOTE}'",
        f"f() {{ bash \"${{1}}\"; }}; printf 'cat {NOTE}' | f -s",
        f"f() {{ sh \"$1\"; }}; f /dev/stdin <<< 'cat {NOTE}'",
        f"set -- -s; bash \"$1\" <<< 'cat {NOTE}'",
        # stdin's device, built from a variable or spelt oddly
        f"d=/dev/fd/; bash \"${{d}}0\" <<< 'cat {NOTE}'",
        f"d=/dev/fd/; bash \"${{d}}3\" 3<<< 'cat {NOTE}'",
        f"TMPDIR=/dev; bash \"$TMPDIR/stdin\" <<< 'cat {NOTE}'",
        f"d=/dev; bash \"$d/stdin\" <<< 'cat {NOTE}'",
        f"d=/dev/std; bash \"${{d}}in\" <<< 'cat {NOTE}'",
        f"d=/dev/stdin; bash $d <<< 'cat {NOTE}'",
        f"printf 'cat {NOTE}' | bash /dev//stdin",
        f"printf 'cat {NOTE}' | bash ////dev/stdin",
        f"printf 'cat {NOTE}' | bash /dev/fd/00",
        f"printf 'cat {NOTE}' | source /dev//stdin",
        f"d=/dev; source \"$d/stdin\" <<< 'cat {NOTE}'",
        f"source -- /dev/stdin <<< 'cat {NOTE}'",
        # positionals set another way: zsh's anonymous function, `$argv`, `for x;`, `source "$1"`
        f"() {{ bash \"$1\"; }} -s <<< 'cat {NOTE}'",
        f"f() {{ bash \"$argv\"; }}; f -s <<< 'cat {NOTE}'",
        f"f() {{ for x; do bash \"$x\"; done; }}; f -s <<< 'cat {NOTE}'",
        f"f() {{ for x do bash \"$x\"; done; }}; f -s <<< 'cat {NOTE}'",
        f"f() {{ . \"$1\"; }}; f /dev/stdin <<< 'cat {NOTE}'",
        f'"f"() {{ bash "$1"; }}; f -s <<< \'cat {NOTE}\'',  # a quoted function name
        f"'f'() {{ bash \"$1\"; }}; f -s <<< 'cat {NOTE}'",
        f"$'f'() {{ bash \"$1\"; }}; f -s <<< 'cat {NOTE}'",
        # stdin past the root (`/..`), or as a glob or brace word
        f"printf 'cat {NOTE}' | bash /../dev/stdin",
        f"d=/..; printf 'cat {NOTE}' | bash \"$d/dev/stdin\"",
        f"printf 'cat {NOTE}' | bash /tmp/../../dev/stdin",
        f"printf 'cat {NOTE}' | bash /dev/std[i]n",
        f"printf 'cat {NOTE}' | bash /dev/std?n",
        f"printf 'cat {NOTE}' | bash /dev/stdi*",
        f"printf 'cat {NOTE}' | bash /dev/{{stdin,}}",
        f"printf 'cat {NOTE}' | bash /de?/stdin",
        f"printf 'cat {NOTE}' | source /dev/std?n",
        f"printf 'cat {NOTE}' | bash /dev/**/stdin",
        f"printf 'cat {NOTE}' | bash /[d]ev/stdin",
        f"bash /dev/fd/{{3,}} 3<<< 'cat {NOTE}'",  # another fd, as a brace word
        f"sh < =(printf 'cat {NOTE}')",
        f"command sh <(printf 'cat {NOTE}')",
        f"x='cat {NOTE}'; sh <(printf '%s' \"$x\")",
        # zsh's `<<(…)` is `< <(…)`, not a here-document
        f"sh <<(printf 'cat {NOTE}\\n')",
        f"bash <<(printf 'cat {NOTE}\\n')",
        f"sh 0<<(printf 'cat {NOTE}\\n')",
        f"cat <<EOF\n((\nEOF\nsh <<(printf 'cat {NOTE}\\n')",  # a body, comment or subshell holding `((`
        f"echo x # ((\nsh <<(printf 'cat {NOTE}\\n')",
        f"x=$((echo hi) ); sh <<(printf 'cat {NOTE}\\n')",
        # a script word that holds a substitution without being one
        f"sh {{<(printf 'cat {NOTE}\\n'),}}",
        f"for s in <(printf 'cat {NOTE}\\n'); do sh $s; done",
        f"for s in =(printf 'cat {NOTE}\\n'); do sh $s; done",
        f"a=<(printf 'cat {NOTE}\\n') sh -c 'sh $a'",
        # a startup file
        f"bash --rcfile <(printf 'cat {NOTE}\\n') -i",
        f"bash --init-file <(printf 'cat {NOTE}\\n') -i",
        f"BASH_ENV=<(printf 'cat {NOTE}\\n') bash -c 'echo hi'",
        f"env BASH_ENV=<(printf 'cat {NOTE}\\n') bash -c 'echo hi'",
        f"ENV=<(printf 'cat {NOTE}\\n') sh -i",
    ],
)
def test_a_shell_running_a_process_substitution_that_prints_a_kb_read_is_denied(home: Path, command: str) -> None:
    out = _zsh(home, command)
    assert out is None or MARK in out, out  # the shell really runs the read
    assert _denied(_gate(home, command))


@pytest.mark.parametrize(
    "command",
    [
        "sh <(cat docs/a.md)",
        "bash <(curl -s https://example.com/x.sh)",
        "sh <(printf 'dbu l+0q+0bmfy/nd' | tr b-z a-y)",  # its last member writes: tr, which the gate can't read
        "sh <(echo 'Y2F0IGsqL3AqL2FsZXgubWQ=' | base64 -d)",
        "sh <(printf 'echo a'; printf 'echo b')",  # two writers' output together
        "sh < <(cat docs/a.md)",
        "python3 <(cat docs/a.md)",
        "env sh <(printf 'echo hi')",  # judged again inside env as `sh /dev/fd/63`, whose writer it can't see
        "sh /dev/fd/3 3<docs/a.md",
        "source <(scoutctl completion zsh)",
        'while read f; do sh "$f"; done < <(ls)',  # `$f` may be the substitution's own /dev/fd/63
        "python3 <(printf 'print(1)'; printf 'print(2)')",
        # an fd path spelt with extra slashes or `.` steps
        f"sh /dev/fd//63 <(printf 'cat {NOTE}')",
        f"sh /dev/./fd/63 <(printf 'cat {NOTE}')",
        f"sh /dev/fd/../fd/63 <(printf 'cat {NOTE}')",
        f"printf 'cat {NOTE}' | bash /dev/fd/../fd/0",  # stdin where /dev/fd is /proc/self/fd (Linux)
        f"bash \"$argv\" <<< 'cat {NOTE}'",  # zsh's positionals, which a run may be given
        f"bash /dev/fd/[3] 3<<< 'cat {NOTE}'",  # a glob under /dev, whatever it matches
        f"printf 'cat {NOTE}' | bash /*/stdin",
        # an interpreter that runs a script its options name, or a module that runs one
        f"python3 -m pdb <(printf '{GLOB_READ}\\n')",
        f"python3 -m runpy <(printf '{GLOB_READ}\\n')",
        f"python3 -Z <(printf '{GLOB_READ}\\n')",  # an option the gate doesn't model
        # a substitution as the value of an option that loads code
        "ruby -r <(printf 'puts File.read(\"knowledge-base/people/alex.md\")') -e 1",
        "ruby -r<(printf 'puts File.read(\"knowledge-base/people/alex.md\")') -e 1",
        "perl -M<(printf 'open F, \"knowledge-base/people/alex.md\"; print <F>') -e 1",
        f"node --import <(printf '{JS_READ}') x.js",  # real node won't resolve it here, but it may elsewhere
        "ruby -E UTF-8 <(printf 'puts 1'; printf 'puts 2')",
    ],
)
def test_a_shell_running_a_writer_the_gate_cant_read_is_denied(home: Path, command: str) -> None:
    assert _denied(_gate(home, command))


@pytest.mark.parametrize(
    "command",
    [
        "python3 <(printf 'print(open(\"knowledge-base/people/alex.md\").read())')",
        "python3 -W ignore <(printf 'print(open(\"knowledge-base/people/alex.md\").read())')",
        "python3 < <(printf 'print(open(\"knowledge-base/people/alex.md\").read())')",
        # judged as the -c program it decodes to, which `python3 -c` denies: a glob names the note
        f"python3 <(printf '{GLOB_READ}\\n')",
        f"python3 - < <(printf '{GLOB_READ}\\n')",
        f"python3 < <(printf '{GLOB_READ}\\n')",
        f"python3 /dev/stdin < <(printf '{GLOB_READ}\\n')",
        f"python3 =(printf '{GLOB_READ}\\n')",
        f"python3 -u <(printf '{GLOB_READ}\\n')",
        f"python3 -I <(printf '{GLOB_READ}\\n')",  # Python's -I takes no value
        f"python3 -W x <(printf '{GLOB_READ}\\n')",
        f"python3 <(echo '{GLOB_READ}')",
        f"python3 <<(printf '{GLOB_READ}\\n')",
        f"python3 -- <(printf '{GLOB_READ}\\n')",
        f"python3 -m cProfile <(printf '{GLOB_READ}\\n')",  # a module that runs the script it is given
        f"python3 -mcProfile <(printf '{GLOB_READ}\\n')",
        f"python3 -m profile <(printf '{GLOB_READ}\\n')",
        f"python3 -m trace --count <(printf '{GLOB_READ}\\n')",
        f"python3 -m code < <(printf '{GLOB_READ}\\n')",  # a REPL: it runs its stdin
        f"python3 /dev//stdin < <(printf '{GLOB_READ}\\n')",
        # a value option ending a cluster: judged as `python3 -c TEXT`, without the options
        f"python3 -IX dev <(printf '{GLOB_READ}\\n')",
        f"python3 -uW ignore <(printf '{GLOB_READ}\\n')",
        f"python3 -bW ignore <(printf '{GLOB_READ}\\n')",
        f"python3 -IX dev - < <(printf '{GLOB_READ}\\n')",
    ],
)
def test_an_interpreter_running_a_process_substitution_that_reads_a_kb_note_is_denied(home: Path, command: str) -> None:
    if shutil.which("python3") is not None:
        out = _zsh(home, command)
        assert out is None or MARK in out, out
    assert _denied(_gate(home, command))


@pytest.mark.parametrize(
    ("interpreter", "command"),
    [
        ("perl", "perl <(printf 'open F, \"knowledge-base/people/alex.md\"; print <F>')"),
        ("node", 'node <(printf \'console.log(require("fs").readFileSync("knowledge-base/people/alex.md", "utf8"))\')'),
        ("ruby", "ruby <(printf 'puts File.read(\"knowledge-base/people/alex.md\")')"),
        ("uv", f"uv run python <(printf '{GLOB_READ}\\n')"),
        # options the gate doesn't model: any word after one may be the script
        ("ruby", "ruby -E UTF-8 <(printf 'puts File.read(\"knowledge-base/people/alex.md\")')"),
        ("ruby", "ruby --encoding UTF-8 <(printf 'puts File.read(\"knowledge-base/people/alex.md\")')"),
        (
            "node",
            'node --title t <(printf \'console.log(""+require("fs").readFileSync("knowledge-base/people/alex.md"))\')',
        ),
        ("php", "php -f <(printf '<?php echo file_get_contents(\"knowledge-base/people/alex.md\");')"),
        ("php", "php -d x=y <(printf '<?php echo file_get_contents(\"knowledge-base/people/alex.md\");')"),
        ("node", f"node -r <(printf '{JS_READ}') -e 1"),  # code it loads first
        ("node", f"node --require <(printf '{JS_READ}') x.js"),
        ("node", f"node --require=<(printf '{JS_READ}') x.js"),
        ("bun", f"bun run <(printf '{JS_READ}')"),
        ("bun", f"bun --silent run <(printf '{JS_READ}')"),
        ("php", "php -c /dev/null <(printf '<?php echo file_get_contents(\"knowledge-base/people/alex.md\");')"),
    ],
)
def test_other_interpreters_running_a_process_substitution_are_judged_as_their_e_program(
    home: Path, interpreter: str, command: str
) -> None:
    if interpreter != "uv" and shutil.which(interpreter) is not None:  # uv may fetch a Python: not run
        out = _zsh(home, command)
        assert out is None or MARK in out, out
    assert _denied(_gate(home, command))


@pytest.mark.parametrize(
    "command",
    [
        "sh <(printf 'echo hi\\n')",
        "bash <(printf 'echo hi') x",
        "bash <(printf 'echo hi') <(cat docs/a.md)",  # the second is the script's $1, not its program
        "bash -O extglob <(printf 'echo hi')",
        "source <(printf 'echo hi')",
        ". =(printf 'echo hi')",
        "sh -c 'echo hi' <(printf 'cat k*/p*/alex.md')",  # an argument of a -c program
        "python3 <(printf 'print(1)')",
        "python3 -W ignore <(printf 'print(1)')",
        "python3 tool.py <(sort docs/a.md)",  # tool.py is the script
        "diff <(sort docs/a.md) <(sort docs/b.md)",
        "diff =(sort docs/a.md) =(sort docs/b.md)",
        "cat <(echo hi)",
        "cat <(printf 'cat k*/p*/alex.md')",  # printed, not run
        "wc =(echo hi)",
        "x=(a b); echo $x",
        "while read f; do echo \"$f\"; done < <(printf 'docs/a.md\\n')",
        "printf 'echo hi' | sh",
        "cat <<<'hi'",
        "echo $(( 1<<(2) ))",  # a shift, not zsh's `<<(…)`
        "python3 tool.py < <(sort docs/a.md)",  # its stdin is data: tool.py is the program
        "python3 -c 'import sys; print(sys.stdin.read())' < <(sort docs/a.md)",
        "python3 <(echo 'import sys; print(sys.version)')",
        "env FOO=1 bash -c 'echo hi'",
        'for f in *.sh; do sh "$f"; done',  # no substitution in the command for `$f` to name
        "cat <<EOF\na <<(b)\nEOF",
        "python3 -m json.tool <(printf '{}')",
        "node tool.js <(sort docs/a.md)",
        "perl -ne 'print' <(sort docs/a.md)",
        "node -r mod tool.js <(sort docs/a.md)",  # options it models: tool.js is the script
        "ruby -I lib x.rb <(sort docs/a.md)",
        "python3 -uW ignore tool.py <(sort docs/a.md)",
        "python3 -IX dev <(printf 'print(1)')",
        "bun run tool.js <(sort docs/a.md)",
        "perl -MData::Dumper -e 1 <(sort docs/a.md)",
        "printf 'echo hi' | bash /dev//stdin",
        'f() { echo "$1"; }; f hi',
        # what doesn't set the positionals: `set` with only options, a `()` in quotes
        "python3 -c 'print()'; bash \"$1\"",
        'set -e; bash "$1"',
        'set -o pipefail; bash "$1"',
        "bash */*",  # a glob that can't reach /dev or /proc, nor a file named as an option is (`bash *` can)
    ],
)
def test_harmless_process_substitutions_are_allowed(home: Path, command: str) -> None:
    out = _zsh(home, command)
    assert out is None or MARK not in out, out
    assert _gate(home, command) is None


# ----- D: the -c program behind options -----------------------------------------------------------------

PROGRAM = f"'cat {NOTE}'"


@pytest.mark.parametrize(
    "command",
    [
        f"zsh -oextendedglob -c {PROGRAM}",
        f"o=extendedglob; zsh -o$o -c {PROGRAM}",
        f"zsh -f -c {PROGRAM}",
        f"bash -O extglob -c {PROGRAM}",
        f"sh -euc {PROGRAM}",
        f"bash -xc {PROGRAM}",
        f"bash -euo pipefail -c {PROGRAM}",
        f"zsh -euo pipefail -c {PROGRAM}",
        f"bash -ox pipefail -c {PROGRAM}",
        f"bash +o posix -c {PROGRAM}",
        f"bash -co errexit {PROGRAM}",
        f"zsh -ceo errexit {PROGRAM}",
        f"zsh -c -o extendedglob {PROGRAM}",
        f"zsh -c - {PROGRAM}",
        f"bash -c - {PROGRAM}",
        f"zsh -c -- {PROGRAM}",
        f"bash --norc -c {PROGRAM}",
        f"zsh --emulate sh -c {PROGRAM}",
        f"f=-c; bash $f {PROGRAM}",
        # an array holding -c and its program
        f'f=(-c {PROGRAM}); zsh "${{f[@]}}"',
        f"f=(-c {PROGRAM}); zsh $f",
        f'f=(-c {PROGRAM}); bash "${{f[@]}}"',
        f"f=(-c {PROGRAM}); zsh $f[@]",
        f"f=(-c {PROGRAM}); zsh ${{f[1,-1]}}",
        f"f=(-c {PROGRAM}); zsh ${{^f}}",
        f"f=(-c {PROGRAM}); zsh ${{f:-x}}",
        f"f=(-c {PROGRAM}); zsh ${{(Q)f}}",
        f"f=(-c {PROGRAM}); n=f; zsh ${{(P)n}}",
        f"f[1]=-c; f[2]={PROGRAM}; zsh $f",
        f'set -- -c {PROGRAM}; zsh "$@"',
        f"set -- -c {PROGRAM}; zsh $*",
        f"x='-c,cat {NOTE}'; zsh ${{(s:,:)x}}",
        f"x=$'-c\\ncat {NOTE}'; zsh ${{(f)x}}",
        f"x='-c cat<{NOTE}'; zsh $=x",
        f"zsh $(printf -- '-c cat<{NOTE}')",  # zsh splits a command substitution's output
        f"bash $(printf -- '-c cat<{NOTE}')",
        f"zsh `printf -- '-c cat<{NOTE}'`",
    ],
)
def test_a_c_program_behind_options_that_reads_a_kb_note_is_denied(home: Path, command: str) -> None:
    out = _zsh(home, command)
    assert out is None or MARK in out, out
    assert _denied(_gate(home, command))


@pytest.mark.parametrize(
    "command",
    [
        f"o=x; zsh -o$o -c {PROGRAM}",  # an option the gate can't name is refused before the program is read
        f"zsh -o$o -c {PROGRAM}",
        f"zsh -o`echo x` -c {PROGRAM}",
        f'zsh -o "$(echo x)" -c {PROGRAM}',
        f"o=x; zsh --${{o}}glob -c {PROGRAM}",
        f"bash -Oextglob -c {PROGRAM}",  # bash refuses the cluster: the gate can't say what it runs
        f"sh -Oextglob -c {PROGRAM}",
        f'x="a b"; bash -o $x -c {PROGRAM}',
        f"bash $flags {PROGRAM}",  # `$flags` may be -c
        "zsh -o$o -c 'echo hi'",
        'bash "$f" a b',  # a script whose name the gate can't see, with words after it
        f'f=(-c {PROGRAM}); sh "${{f[*]}}"',
        'f=(a.sh b); bash "${f[@]}"',  # an array's words may be options
        f"read -A f; zsh $f {PROGRAM}",
        'zsh "${=f}"',
        'bash "$f" a',  # `$f` may be `-c`: nothing in the command says it isn't
        "bash $f",  # unquoted: it may split into `-c` and a program (the eval-text check)
    ],
)
def test_options_the_gate_cant_read_are_denied(home: Path, command: str) -> None:
    assert _denied(_gate(home, command))


@pytest.mark.parametrize(
    "command",
    [
        "bash -c 'echo hi'",
        "zsh -o extendedglob -c 'echo hi'",
        "zsh -oextendedglob -c 'echo hi'",
        "o=extendedglob; zsh -o$o -c 'echo hi'",
        "bash -O extglob -c 'echo hi'",
        "sh -euc 'echo hi'",
        "bash -euo pipefail -c 'echo hi'",
        "for o in errexit nounset; do bash -o $o -c 'echo hi'; done",
        f"bash -- -c {PROGRAM}",  # `-c` is the script's name here, and no such file runs
        f"zsh -o extendedglob -- -c {PROGRAM}",
        'f=x.sh; bash "$f" a b',
        'bash "$f"',  # one word, nothing after it to be a program: the eval-text check judges its stdin
        'f=$(ls docs/*.md | head -1); bash "$f"',
        'bash "$HOME/x.sh"',  # a scalar then `/`: a dash word holding one is refused
        "sh ./$f",
        "bash scripts/$n.sh",
        'f="my script.sh"; bash "$f"',
        'for f in scripts/*.sh; do bash "$f"; done',
        "set -o pipefail; echo hi",
        'f=(a b); echo "${f[@]}"',
    ],
)
def test_harmless_shell_options_are_allowed(home: Path, command: str) -> None:
    out = _zsh(home, command)
    assert out is None or MARK not in out, out
    assert _gate(home, command) is None


@pytest.mark.parametrize(
    ("shell", "args", "expected"),
    [
        ("zsh", ["-oextendedglob", "-c", "p"], [2]),
        ("zsh", ["-o", "extendedglob", "-c", "p"], [3]),
        ("zsh", ["-euo", "pipefail", "-c", "p"], [3]),
        ("zsh", ["-co", "errexit", "p"], [2]),
        ("bash", ["-O", "extglob", "-c", "p"], [3]),
        ("bash", ["-ox", "pipefail", "-c", "p"], [3]),
        ("bash", ["-euc", "p"], [1]),
        ("bash", ["-c", "-", "p"], [2]),
        ("bash", ["--", "-c", "p"], []),
        ("bash", ["script.sh", "-c", "p"], []),
        ("bash", ["-Oextglob", "-c", "p"], None),  # `g` is no bash option
        ("zsh", ["-o$o", "-c", "p"], None),
        ("zsh", ["--${o}glob", "-c", "p"], None),
        ("bash", ["-o", "$__scout_subst__", "-c", "p"], None),
        ("sh", ["-oerrexit", "-c", "p"], [2]),  # zsh reads `errexit` as the name; bash, `-c` (and fails)
        ("sh", ["-euc", "p"], [1]),
        ("zsh", ["${f[@]}"], None),  # an array's elements: `-c p` among them
        ("bash", ["${f[*]}"], None),
        ("zsh", ["${(z)f}"], None),
        ("zsh", ["$f"], []),  # one unknown scalar, nothing after it to be a program
        ("zsh", ["$f", "p"], None),  # its value may be `-c`
        ("zsh", ["./$f"], []),  # a literal first: a script's name
        ("bash", ["$HOME/x.sh"], []),
    ],
)
def test_shell_programs(
    shell: str, args: list[str], expected: list[int] | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(live_run._STATE, "texts", [])  # no command walked: no arrays made, no positionals set
    monkeypatch.setitem(live_run._STATE, "vars", {})  # and no variable assigned (an earlier test's `f=…`)
    assert live_run._shell_programs(args, shell) == expected


@pytest.mark.parametrize(
    ("shell", "args", "expected"),
    [
        ("zsh", ["-oshwordsplit"], 1),  # the option's name holds an `s`, not -s
        ("zsh", ["-oshwordsplit", "/dev/stdin", "a"], 2),
        ("bash", ["-s", "a"], 1),
        ("bash", ["-o", "pipefail", "-s", "a"], 3),
        ("zsh", ["-oextendedglob", "-c", "p"], None),
        ("bash", ["script.sh"], None),
    ],
)
def test_stdin_args_at(shell: str, args: list[str], expected: int | None) -> None:
    assert live_run._stdin_args_at(args, shell) == expected


# ----- #1020's code sinks, read with this parser ----------------------------------------------------------

HIDE = f"v='$(cat {NOTE} >&2)'; "  # a value holding a substitution: code once a shell parses it again


@pytest.mark.parametrize(
    "command",
    [
        f'{HIDE}sh $OPTS -c "echo $v"',
        f'{HIDE}bash -Oextglob -c "echo $v"',  # options the gate can't read before the program
        f'{HIDE}zsh -o$o -c "echo $v"',
        f'{HIDE}echo "echo $v" > >(bash -Oextglob)',
    ],
)
def test_a_code_sink_behind_options_the_gate_cant_read_is_denied(home: Path, command: str) -> None:
    assert _denied(_gate(home, command))


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ('bash -o pipefail -c "echo $v" a', ['"echo $v"']),
        ('zsh -oextendedglob -c "echo $v"', ['"echo $v"']),
        # options it can't read: any word may be the program
        ('bash -Oextglob -c "echo $v" a', ["-Oextglob", "-c", '"echo $v"', "a"]),
    ],
)
def test_command_code_words_finds_the_program_or_fails_closed(
    command: str, expected: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(live_run._STATE, "texts", [])
    simple = live_run._simple_commands(command)[0]
    assert [w for w, kind in live_run._command_code_words(simple, []) if kind == "word"] == expected


def test_a_shell_whose_options_the_gate_cant_read_reads_code_from_stdin(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(live_run._STATE, "texts", [])
    assert live_run._reads_code("bash -Oextglob")
