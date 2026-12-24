"""A command substitution hidden in a value the shell evaluates again is denied.

Arithmetic reads a variable's value as an expression, and bash expands an array subscript in it, so
``x='a[$(cat <KB glob>)]'; echo $((x))`` runs the ``cat`` while its text sits in single quotes, where the gate reads
it as data (found in a review of the agy runtime PR, 2026-12-11). zsh evaluates ``x='$(…)'`` in arithmetic too, and
its ``${(e)v}`` and ``${(%)v}`` run a value's substitutions; bash's ``${!x}``, ``[[ -v $x ]]`` and ``${v@P}`` read a
value as a name or a prompt. With a glob for the path, no KB name is in the text either. So a variable whose value
holds a command substitution or a backtick, or one the gate can't read at all (a command's output, ``read``,
``$'…'``, another variable's value), is denied once arithmetic or one of those expansions reads it, by name or through
another variable's value. Ordinary arithmetic on literal numbers, counters and ``wc -l`` output keeps passing.

Synthetic vault and HOME only, through the whole hook (:func:`scout.hooks.kb_read_gate.run`), and through the shell
pre-filter, which must hand each of these to Python.
"""

from __future__ import annotations

import gc
import json
import subprocess
import time
from pathlib import Path

import pytest

from scout.hooks import kb_read_gate as gate
from scout.kb import live_run
from tests.unit.test_hooks_kb_read_gate import RUN, _denied, _payload

PREFILTER = Path(__file__).resolve().parents[3] / "hooks" / "prefilter.sh"
NOTE = "knowledge-base/people/priya.md"
GLOB = "k*/p*/priya.md"  # the note, spelled with no KB name in it
READ = f"cat {GLOB} >&2"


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


# ----- a substitution in a value that arithmetic or an expansion evaluates ------------------------------------

SINKS = [
    # the review's forms (bash 3.2 runs each; zsh runs the (e), (%) and `x='$(…)'` ones)
    f"x='a[$({READ})]'; echo $((x))",
    f"x='a[$({READ})]'; (( x ))",
    f"x='a[$({READ})]'; let y=x",
    f"x='a[$({READ})]'; declare -i y; y=x",
    f"x='a[$({READ})]'; [[ $x -eq 0 ]]",
    f"x='a[$({READ})]'; b=(1 2); echo ${{b[x]}}",
    f"x='a[$({READ})]'; s=abc; echo ${{s:x}}",
    f"v='$({READ})'; echo ${{(e)v}}",
    # the same sink, other spellings
    f"x='a[$({READ})]'; echo $(( $x ))",
    f"x='a[$({READ})]'; echo \"$((x))\"",
    f"x='$({READ})'; (( x ))",  # zsh evaluates the value's substitution itself
    f"x='a[`{READ}`]'; echo $((x))",
    f'x="a[\\$({READ})]"; echo $((x))',
    f"x='a[$({READ})]'; y=x; (( y ))",  # through another variable's value
    f"x='a[$({READ})]'; y=x; z=y; echo $((z))",
    f"x='a[$({READ})]'; typeset -i y; y=x",
    f"x='a[$({READ})]'; integer y=x",
    f"x='a[$({READ})]'; f() {{ local -i y=x; }}; f",
    f"x='a[$({READ})]'; test $x -eq 0",  # zsh's test reads its operands as arithmetic
    f"x='a[$({READ})]'; [ \"$x\" -gt 0 ]",
    f"x='a[$({READ})]'; printf '%d' x",
    f"x='a[$({READ})]'; echo $[x]",
    # from #1020's review: bash forms, in its spellings, and arithmetic inside eval's text
    f"v='a[$({READ})]'; [[ $v -eq 0 ]]",
    f"v='a[$({READ})]'; (( v ))",
    f"v='$({READ})'; (( a[$v] ))",
    f"v='x[$({READ})]'; (( a[$v] ))",
    f"y='a[$({READ})]'; v=y; eval \"(( $v ))\"",
    f"v='a[$({READ})]'; eval \"(( $v ))\"",
    f"x='a[$({READ})]'; shift x",
    f"x='a[$({READ})]'; a[x]=1",
    f"x='a[$({READ})]'; cat <<EOF\n$((x))\nEOF",  # an expanding here-document's arithmetic
    f"x=b; x+='[$({READ})]'; echo $((x))",
    f"x=('a[$({READ})]'); echo $((x))",
    f"for x in 'a[$({READ})]'; do echo $((x)); done",
    f"x='a[<(cat {GLOB})]'; echo $((x))",  # a process substitution, over-read on purpose
    # a value read as a name, or a prompt
    f"x='a[$({READ})]'; echo ${{!x}}",
    f"x='a[$({READ})]'; [[ -v $x ]]",
    f"x='a[$({READ})]'; test -v \"$x\"",
    f"x='a[$({READ})]'; echo ${{(P)x}}",
    f"v='$({READ})'; echo ${{(%)v}}",
    f"v='$({READ})'; echo \"${{v@P}}\"",
    f"v='$({READ})'; echo ${{(e)=v}}",
    f"v='$({READ})'; echo \"${{(e)v}}\"",
    # a value the gate can't read, which may hold one
    f"read -r x <<< 'a[$({READ})]'; echo $((x))",
    f"x=$'a[\\x24(cat {GLOB} >&2)]'; echo $((x))",
    f"p='$'; x=\"a[${{p}}(cat {GLOB} >&2)]\"; echo $((x))",
    "read -r x < docs/a.md; echo $((x))",
    "read -r y < docs/a.md; x=$y; echo $((x))",  # through a plain reference to it
    f"set -- 'a[$({READ})]'; echo $(( $1 ))",  # a positional parameter in arithmetic
    # in a shell the command starts
    f"bash -c \"x='a[\\$({READ})]'; echo \\$((x))\"",
    f"zsh -c \"v='\\$({READ})'; echo \\${{(e)v}}\"",
    # a builtin's name or option quoted (review round 1: the shell takes the quotes off)
    f"x='a[$({READ})]'; 'let' y=x",
    f"x='a[$({READ})]'; \\let y=x",
    f"x='a[$({READ})]'; \"let\" y=x",
    f"x='a[$({READ})]'; $'let' y=x",
    f"x='a[$({READ})]'; 'declare' -i y; y=x",
    f"x='a[$({READ})]'; 'typeset' -i y=x",
    f"x='a[$({READ})]'; declare '-i' y; y=x",
    f"x='a[$({READ})]'; declare ''-i y; y=x",
    f"x='a[$({READ})]'; 'shift' x",
    f"x='a[$({READ})]'; f(){{ 'return' x; }}; f",
    f"x='a[$({READ})]'; [[ $x '-eq' 0 ]]",
    # an index in an array assignment, read as arithmetic (bash and zsh)
    f"x='a[$({READ})]'; a=([x]=1)",
    f"x='a[$({READ})]'; a+=([x]=1)",
    f"x='a[$({READ})]'; declare -a a=([x]=1)",
    f"x='a[$({READ})]'; a=( [x]=1 )",
    # zsh: a value read as a glob pattern, whose qualifiers run code, and prompt expansion under PROMPT_SUBST
    f"v='*(e.{READ}.)'; echo ${{~v}}",
    f"v='*(e.{READ}.)'; echo $~v",
    f"setopt globsubst; v='*(e.{READ}.)'; echo $v",
    f"setopt GLOB_SUBST; v='*(e.{READ}.)'; echo $v",
    f"emulate sh; v='*(e.{READ}.)'; echo $v",
    f"setopt promptsubst; v='$({READ})'; print -P \"$v\"",
    f"setopt promptsubst; print -P '$({READ})'",
    f"echo ${{(e):-'$({READ})'}}",
    # GREP_OPTIONS puts words before grep's count (BSD grep), so the count may hold code (review round 1)
    f"p='[$({READ})]'; GREP_OPTIONS=\"-H --label=a$p\" bash -c 'x=$(grep -c q < docs/a.md); echo $((x))'",
    f"p='[$({READ})]'; export GREP_OPTIONS=\"-H --label=a$p\"; x=$(grep -c q < docs/a.md); echo $((x))",
    f'p=\'[$({READ})]\'; export GREP_"OPTIONS"="-H --label=a$p"; x=$(grep -c q < docs/a.md); echo $((x))',
    # review round 3: a quoted array assignment bash parses again, nested flags, an option set by a built name,
    # and a prompt that runs its value
    f"x='a[$({READ})]'; declare -a 'a=([x]=1)'",
    f"x='a[$({READ})]'; f(){{ local -a \"a=([x]=1)\"; }}; f",
    f"x='a[$({READ})]'; k=x; declare -a \"a=([$k]=1)\"",
    f"v='*(e.{READ}.)'; echo ${{~${{v}}}}",
    f"v='$({READ})'; echo ${{(e)${{v}}}}",
    f"o=globsubs; setopt ${{o}}t; v='*(e.{READ}.)'; echo $v",
    f"o=GLOB_SUBST; options[$o]=on; v='*(e.{READ}.)'; echo $v",
    f"unsetopt noglobsubst; v='*(e.{READ}.)'; echo $v",
    f"zsh -o globsubst -c 'v=\"*(e.{READ}.)\"; echo $v'",
    f"PS4='$({READ})'; set -x; :",
    f"PS4='$({READ})' bash -xc ':'",
    f"setopt promptsubst; PS4='$({READ})'; set -x; :",
    f"PROMPT='$({READ})'; print -P \"$PROMPT\"",
    # review round 4: a prompt set from a variable stores its text; emulate's -o; the whole options array;
    # PROMPT_COMMAND the gate can't read
    f"x='$({READ})'; PS4=$x; set -x; :",
    f"x='$({READ})'; PS4=\"$x\"; set -x; :",
    f"x='$({READ})'; PS4=${{x}}; set -x; :",
    f"x='$({READ})'; export PS4=$x; bash -xc ':'",
    f"x='$({READ})'; PS4=$x bash -xc ':'",
    f"x='$({READ})'; setopt promptsubst; PS4=$x; set -x; :",
    f"v='*(e.{READ}.)'; emulate zsh -o globsubst -c 'echo $v'",
    f"v='*(e.{READ}.)'; f() {{ emulate -L zsh -o globsubst; echo $v; }}; f",
    f"v='$({READ})'; emulate zsh -o promptsubst -c 'print -P \"$v\"'",
    f"v='*(e.{READ}.)'; options+=(globsubst on); echo $v",
    f"v='*(e.{READ}.)'; options=(${{(kv)options}} globsubst on); echo $v",
    # review round 5: a prompt from a positional parameter; prompt and PROMPT_COMMAND names behind `$'…'` or env;
    # zsh's function table and hook arrays from values
    f"set -- '$({READ})'; PS4=$1; set -x; :",
    f"set -- '$({READ})'; PS4=\"$*\"; set -x; :",
    f"x='$({READ})'; declare $'PS\\x34'\"=$x\"; set -x; :",
    f"x='$({READ})'; export $'PS\\x34'\"=$x\"; bash -xc ':'",
    f"x='$({READ})'; env \"PS4=$x\" bash -xc ':'",
    f"env 'PS4=$({READ})' bash -xc ':'",
    f"x='{READ}'; declare -x $'PROMPT\\x5fCOMMAND'\"=$x\"",
    f"v='{READ}'; functions[precmd]=$v",
    "f=myhook; precmd_functions+=($f)",
    # review round 6: an env option's value doesn't end env's assignments, and env -S splits a string into more
    f"env -u X 'PS4=$({READ})' bash -xc ':'",
    f"env -C docs 'PS4=$({READ})' bash -xc ':'",
    f"env --unset X 'PS4=$({READ})' bash -xc ':'",
    f"env --unset=X 'PS4=$({READ})' bash -xc ':'",
    f"x='$({READ})'; env -u X \"PS4=$x\" bash -xc ':'",
    "env --split-string='PS4=x bash -xc :'",
    "env -S 'PROMPT_COMMAND=date' bash -xc ':'",
    "env -S'bash -xc :' x",
    # review round 7: env reached by its path, escaped, or through a runner (exec, timeout, nice, sudo, …)
    f"/usr/bin/env 'PS4=$({READ})' bash -xc ':'",
    f"/usr/bin/env -u X 'PS4=$({READ})' bash -xc ':'",
    f"\\env 'PS4=$({READ})' bash -xc ':'",
    f"exec env 'PS4=$({READ})' bash -xc ':'",
    f"timeout 5 env 'PS4=$({READ})' bash -xc ':'",
    f"timeout -s KILL 5 env 'PS4=$({READ})' bash -xc ':'",
    f"nice -n 5 env 'PS4=$({READ})' bash -xc ':'",
    f"caffeinate env 'PS4=$({READ})' bash -xc ':'",
    f"sudo env 'PS4=$({READ})' bash -xc ':'",
    f"stdbuf -oL env 'PS4=$({READ})' bash -xc ':'",
    f"x='$({READ})'; exec env \"PS4=$x\" bash -xc ':'",
    "/usr/bin/env -S 'PS4=x bash -xc :'",
    "exec env -S 'PS4=x bash -xc :'",
    # review round 8: env wherever it stands, behind a program no list names, or after a word built as it runs
    f"arch -arm64 env 'PS4=$({READ})' bash -xc ':'",
    f"taskpolicy -b env 'PS4=$({READ})' bash -xc ':'",
    f"lockf ./lk env 'PS4=$({READ})' bash -xc ':'",
    f"sandbox-exec -p '(version 1)(allow default)' env 'PS4=$({READ})' bash -xc ':'",
    f"find . -maxdepth 0 -exec env 'PS4=$({READ})' bash -xc ':' \\;",
    f"chrt -o 0 env 'PS4=$({READ})' bash -xc ':'",
    f"taskset -c 0 env 'PS4=$({READ})' bash -xc ':'",
    f"doas env 'PS4=$({READ})' bash -xc ':'",
    f"xcrun env 'PS4=$({READ})' bash -xc ':'",
    f"dtrace -c env 'PS4=$({READ})' bash -xc ':'",
    f"xargs -J % env 'PS4=$({READ})' bash -xc ':' < docs/a.md",
    f"t=5; timeout $t env 'PS4=$({READ})' bash -xc ':'",
    "t=5; timeout \"$t\" env 'PS4=x' bash -xc ':'",
    "t=5; timeout $t env -S 'PS4=x bash -xc :'",
    # review round 9: env's words from input through xargs, and a name a shell reads set by any program
    f"printf '%s\\n' \"'PS4=\\$({READ})' bash -xc :\" | xargs env",
    "printf '%s\\n' \"'PS4=x'\" | xargs -I{} env {} bash -xc ':'",
    "printf '%s\\n' PS4=x | xargs -I % env % bash -xc ':'",
    "printf '%s\\n' PS4=x | xargs -J % env % bash -xc ':'",
    f"arch -e 'PS4=$({READ})' -arm64 bash -xc ':'",
    f"sudo 'PS4=$({READ})' bash -xc ':'",
    f"E=env; $E 'PS4=$({READ})' bash -xc ':'",
    f"ln -s /usr/bin/env /tmp/e; /tmp/e 'PS4=$({READ})' bash -xc ':'",
    # review round 10: env fed by xargs whenever its command reads input; an exported bash function, set by any
    # program; an `arch -e` value built as the command runs
    "printf 'PS4=x\\0' | xargs -0 env",
    "printf 'PS4=x\\n' | xargs -n1 env",
    "printf 'PS4=x\\n' | xargs -L1 env 2>/dev/null",
    f"x='PS4=$({READ})'; arch -e \"$x\" -arm64 bash -xc ':'",
    "arch -e 'BASH_FUNC_x%%=() { date; }' -arm64 bash -c x",
    "env 'BASH_FUNC_x%%=() { date; }' bash -c x",
    "sudo 'BASH_FUNC_x%%=() { date; }' bash -c x",
    # review round 11: arch wherever it stands, or after another arch option (env fed on input: FED_ENV)
    f"x='PS4=$({READ})'; command arch -e \"$x\" -arm64 bash -xc ':'",
    f"x='PS4=$({READ})'; exec arch -e \"$x\" -arm64 bash -xc ':'",
    f"x='PS4=$({READ})'; timeout 5 arch -e \"$x\" -arm64 bash -xc ':'",
    f"x='PS4=$({READ})'; arch -arm64 -e \"$x\" bash -xc ':'",
    # review round 12: a built word among a runner's options; a program word a variable names, through the literal
    # value it is given (an `env -S` value walked as a command line of its own: FED_ENV)
    f"o=-arm64; x='PS4=$({READ})'; arch $o -e \"$x\" bash -xc ':'",
    f"o=-arm64; x='PS4=$({READ})'; arch \"$o\" -e \"$x\" bash -xc ':'",
    f"a=arch; x='PS4=$({READ})'; $a -e \"$x\" -arm64 bash -xc ':'",
    f"a=arch; x='PS4=$({READ})'; timeout 5 ${{a}} -e \"$x\" -arm64 bash -xc ':'",
    # review round 13: a program word built from variables any other way may be arch or env (pieces, a loop, a value
    # built from an empty variable, an array)
    f"x='PS4=$({READ})'; a=ar; b=ch; $a$b -e \"$x\" -arm64 bash -xc ':'",
    f"x='PS4=$({READ})'; for a in arch; do $a -e \"$x\" -arm64 bash -xc ':'; done",
    f"x='PS4=$({READ})'; b=; a=arch$b; $a -e \"$x\" -arm64 bash -xc ':'",
    f"x='PS4=$({READ})'; a=(arch -e); \"${{a[@]}}\" \"$x\" -arm64 bash -xc ':'",
]


# ----- an interactive shell fed commands on its input (review round 5) ----------------------------------------

INTERACTIVE = [
    f"c='{READ}'; PROMPT_COMMAND=$c bash --norc -i <<< ':'",
    f"export $'PROMPT\\x5fCOMMAND={READ}'; bash --norc -i <<< ':'",
    f"env 'PROMPT_COMMAND={READ}' bash --norc -i <<< ':'",
    f"v='{READ}'; zsh -f -i <<< 'functions[precmd]=$v'",
    "bash -i <<< ':'",
    "bash --norc -xi <<< ':'",
    "exec bash -i < docs/a.md",
    "env FOO=1 bash -i <<< ':'",
    "echo ':' | zsh -f -i",
    "zsh -o interactive < docs/a.md",
    "zsh --interactive <<EOF\n:\nEOF",
    f"x='$({READ})'; PS1=$x bash --norc -i <<< ':'",
    f"x='$({READ})'; PROMPT=$x zsh -f -o promptsubst -i <<< ':'",
    "bash -c 'bash -i' <<< ':'",
    # review round 6: a prefix option's value, versioned shell names, and sh's -c with ENV named
    "env -u X bash -i <<< ':'",
    "nice -n 5 bash -i <<< ':'",
    "bash5 -i <<< ':'",
    "bash-5.2 -i <<< ':'",
    "env -S 'FOO=1' bash -i <<< ':'",
    "/opt/homebrew/bin/zsh-5.9 -i <<< ':'",
    "ENV=f sh -i -c ':' <<< x",
    # review round 7: a -c shell given a startup file (its own input, or one set by name), and runners before a shell
    f"bash --rcfile /dev/stdin -i -c ':' <<< '{READ}'",
    f"bash --init-file /dev/stdin -ic ':' <<< '{READ}'",
    f"bash --rcfile /dev/stdin -i -c ':' <<'EOF'\n{READ}\nEOF",
    f"printf '%s' '{READ}' | bash --rcfile /dev/stdin -i -c ':'",
    "ZDOTDIR=./zd zsh -i -c ':' <<< x",
    "export ENV=/dev/stdin; sh -i -c ':' <<< x",
    "timeout 5 bash -i <<< ':'",
    "sudo -u nobody bash -i <<< ':'",
    # review round 8: a shell behind a program no list names or a word built as it runs; ENV set without `ENV=`
    "arch -arm64 bash -i <<< ':'",
    "t=5; timeout $t bash -i <<< ':'",
    f": ${{ENV:=/dev/stdin}}; export ENV; sh -i -c ':' <<< '{READ}'",
    f"printf -v ENV /dev/stdin; export ENV; sh -i -c ':' <<< '{READ}'",
    f"read -r ENV <<< /dev/stdin; export ENV; sh -i -c ':' <<< '{READ}'",
    # A feed inside `$(…)` stays there only when what it runs starts no shell (round 13, with #1020's `bash "$f"`).
    f"o=$(echo -i | head -1); bash \"$o\" <<< '{READ}'",
]


# Where #1020's check finds a value expanded into code the shell parses (a here-string fed to a shell, `"$x"` where
# a program built at run time stands), its reason wins: both deny the command.
_SINK_FORMS = (live_run.EVAL_SINK_FORM, live_run.EVAL_TEXT_FORM)
_SINK_WORDS = ("evaluates again", "parses again")


@pytest.mark.parametrize("command", INTERACTIVE)
def test_an_interactive_shell_fed_on_its_input_is_denied(home: Path, command: str) -> None:
    reason = _denied(_run(home, command))
    assert "interactive shell" in reason or "parses again" in reason, reason
    found = live_run.run_escape(command, kb_read=lambda _r, _h: None)
    assert found in (live_run.INTERACTIVE_FORM, live_run.EVAL_TEXT_FORM), found
    assert _reaches_python(command), command


@pytest.mark.parametrize("command", SINKS)
def test_a_substitution_a_value_hides_is_denied(home: Path, command: str) -> None:
    reason = _denied(_run(home, command))
    assert any(words in reason for words in _SINK_WORDS), reason


@pytest.mark.parametrize("command", SINKS)
def test_run_escape_names_the_eval_sink_form(command: str) -> None:
    assert _escape(command) in _SINK_FORMS


@pytest.mark.parametrize("command", SINKS)
def test_the_prefilter_hands_each_to_python(command: str) -> None:
    assert _reaches_python(command), command


# An env xargs feeds from input however the input reaches it: from a file or a here-string (review round 10), `|&`,
# a group, a subshell, a process substitution, a function called later, a nested shell's program or a coprocess
# (round 11). The hook's write rule or KB-folder rule refuses each first (xargs's program may write a path the gate
# can't resolve); run_escape alone names the eval sink.
# Denied through the hook by a rule that fires first (the write rule; the KB rule once the gate reads the literal
# text a shell runs), while run_escape still names an eval or interactive form for them.
EARLIER_REASON = [
    f"x=$(echo '{READ}' | bash -i)",
    f"x=$(cat <<< '{READ}' | xargs bash -i)",
    f"x='PS4=$({READ})'; f(){{ c=$1; shift; $c -e \"$x\" -arm64 bash -xc :; }}; f arch",
    f"env $'PROMPT\\x5fCOMMAND={READ}' bash --norc -i <<< ':'",
    # A function that starts `bash -i`, fed inside `$(…)`: #1034's piped-shell walk judges the fed text first.
    f"g(){{ bash -i; }}; x=$(echo '{READ}' | g)",
    # A startup file under /dev/fd: #1035 denies a shell script on an fd whose writer the gate can't see first.
    f"bash --rcfile /dev/fd/3 -i -c ':' 3<<< '{READ}'",
]


@pytest.mark.parametrize("command", EARLIER_REASON)
def test_run_escape_still_names_an_eval_form(command: str) -> None:
    assert _escape(command) in (*_SINK_FORMS, live_run.INTERACTIVE_FORM)


def test_a_startup_file_on_an_fd_is_denied_through_the_hook(home: Path) -> None:
    _denied(_run(home, f"bash --rcfile /dev/fd/3 -i -c ':' 3<<< '{READ}'"))
    _denied(_run(home, f"bash --rcfile /dev/fd/3 -c ':' 3<<< '{READ}'"))  # no -i: the fd's script is still judged


FED_ENV = [
    "xargs env < docs/a.md",
    "xargs env <<< \"'PS4=x' bash -xc :\"",
    f"printf '%s\\n' \"'PS4=$({READ})' bash -xc :\" |& xargs env",
    f"printf '%s\\n' \"'PS4=$({READ})' bash -xc :\" | {{ xargs env; }}",
    "printf 'PS4=x\\n' | ( xargs env )",
    "printf 'PS4=x\\n' > >(xargs env)",
    "f() { xargs env; }; printf 'PS4=x\\n' | f",
    "printf 'PS4=x\\n' | bash -c 'xargs env'",
    "coproc xargs env",
    # review round 12: an `env -S` value walked as a command line of its own
    f"printf '%s\\n' \"'PS4=$({READ})' bash -xc :\" | env -S 'xargs env'",
    f"printf '%s\\n' \"'PS4=$({READ})' bash -xc :\" | env -S 'nice xargs env'",
    f"printf '%s\\n' \"'PS4=$({READ})' bash -xc :\" | env --split-string='nice xargs env'",
    # review round 13: more `env -S` values than the walk follows are held, and a loop's literal words name the runner
    "env -S true; " * 70 + f"printf '%s\\n' \"'PS4=$({READ})' bash -xc :\" | env -S 'xargs env'",
    f"for e in env; do printf '%s\\n' \"'PS4=$({READ})' bash -xc :\" | xargs $e; done",
]

# Denied by an earlier rule, and still: a name built from such a value is a target the gate can't read (a dynamic
# name), an unquoted escaped value is a word the walk reads as a glob, and a function's argument is filled in and
# read as the note it names.
OTHER_RULES = [
    'y=$(cat docs/a.md); x="${y}"; (( x ))',  # a command's output in arithmetic may set PATH: PATH_FORM names it
    r"x=a[\$\(cat\ k*/p*/priya.md\ \>\&2\)]; echo $((x))",
    f"f() {{ echo $(( $1 )); }}; f 'a[$({READ})]'",
    f"x='a[$({READ})]'; printf -v \"$x\" 1",
    f"x='a[$({READ})]'; read -r \"$x\" <<< 1",
    f"x='a[$({READ})]'; declare \"$x=1\"",
    f"x='a[$({READ})]'; unset \"$x\"",
    f"x='a[$({READ})]'; export \"$x\"",
    f"x='a[$({READ})]'; f() {{ local \"$x\"; }}; f",
    # a quoted pattern that starts with `-` is an option to grep, without `-e` or `--` before it
    "n=$(grep -c '-H' docs/a.md); echo $((n + 1))",
    # review round 4: a literal PROMPT_COMMAND is walked like a trap's command, so its read is judged as one
    f"PROMPT_COMMAND='{READ}' bash --norc -i <<< ':'",
    # review round 5: env -i clears the environment (the env rule) and a quoted subscripted target is a name the
    # gate can't read (the dynamic-name rule): both denied before this check
    "env -i bash -i <<< ':'",
    f"v='{READ}'; typeset 'functions[precmd]'=$v",
    # review round 6: env words the gate can't place, denied by earlier rules (env -i; a word built at run time)
    f"env -iu X 'PS4=$({READ})' bash -xc ':'",
    f"env -S 'PS4=$({READ}) bash -xc :'",
    f"env $o 'PS4=$({READ})' bash -xc ':'",
    # review round 7: a PROMPT_COMMAND env sets through a runner is walked like a trap's command, HOME set for a
    # -c shell is the HOME rule's, and a word built at run time after a runner is the dynamic-word rule's
    f"exec env 'PROMPT_COMMAND={READ}' bash -i",
    f"timeout 5 env 'PROMPT_COMMAND={READ}' bash -i",
    "HOME=. bash -i -c ':' <<< x",
    f"exec /usr/bin/env $o 'PS4=$({READ})' bash -xc ':'",
    # review round 8: env's PROMPT_COMMAND behind a program no list names, walked like a trap's command
    f"taskpolicy -b env 'PROMPT_COMMAND={READ}' bash -i",
    # review round 9: a PROMPT_COMMAND set through env under another name, walked like a trap's command
    f"/tmp/e 'PROMPT_COMMAND={READ}' bash -i",
    # review round 12: a program built as the command runs, given a built value (the built-command-word rule)
    f"x='PS4=$({READ})'; $(printf arch) -e \"$x\" -arm64 bash -xc ':'",
    # #1036 review: a backquote quoted to this shell is still live to a program that runs the text again
    "python3 <<< 'import os; os.system(\"cat `echo k*/p*/n.md`\")'",
    "python3 <<< $'import os; os.system(\"cat `echo k*/p*/n.md`\")'",
    "perl <<< 'system(\"cat `echo k*/p*/n.md`\")'",
    "ruby <<< 'system(\"cat `echo k*/p*/n.md`\")'",
    'node <<< \'require("child_process").execSync("cat `echo k*/p*/n.md`")\'',
    "php <<< '<?php system(\"cat `echo k*/p*/n.md`\");'",
    "lua <<< 'os.execute(\"cat `echo k*/p*/n.md`\")'",
    "Rscript - <<< 'system(\"cat `echo k*/p*/n.md`\")'",
    "echo 'puts [exec sh -c \"cat `echo k*/p*/n.md`\"]' | tclsh",
    "watch 'cat `echo k*/p*/n.md`'",
    *FED_ENV,
    *EARLIER_REASON,
]


@pytest.mark.parametrize("command", OTHER_RULES)
def test_the_forms_an_earlier_rule_denies_stay_denied(home: Path, command: str) -> None:
    _denied(_run(home, command))
    assert _reaches_python(command), command


# The same flows reading a knowledge-base note: the count, or a line used as code in arithmetic or eval (the
# 50-run replay of #1017). Each reaches Python, whose KB read rule refuses the read itself.
KB_READS = [
    'n=$(grep -c "a\\.b\\\\s" knowledge-base/projects/p/n.md); echo $((n+1))',
    "v=$(head -1 knowledge-base/projects/p/n.md); echo $((v))",
    'v=$(head -1 knowledge-base/projects/p/n.md); eval "echo $v"',
]


@pytest.mark.parametrize("command", KB_READS)
def test_a_count_or_value_read_from_the_kb_stays_denied(home: Path, command: str) -> None:
    _denied(_run(home, command))
    assert _reaches_python(command), command


@pytest.mark.parametrize("command", FED_ENV)
def test_env_fed_by_xargs_from_a_file_is_an_eval_sink_too(command: str) -> None:
    assert _escape(command) in _SINK_FORMS


# ----- ordinary arithmetic, and values with a substitution no arithmetic reads ---------------------------------

ALLOWED = [
    "n=3; (( n > 1 )) && echo ok",
    "n=0; for f in docs/*; do n=$((n+1)); done; echo $n",
    "i=0; while (( i < 3 )); do i=$((i+1)); done; echo $i",
    "total=$(wc -l < docs/a.md); echo $((total / 2))",
    "lines=$(wc -l < docs/a.md); if [[ $lines -gt 10 ]]; then echo big; fi",
    "start=$(date +%s); end=$(date +%s); echo $((end - start))",
    'out=$(grep -c x docs/a.md); [ "$out" -eq 0 ] && echo none',
    "x=abc; echo ${x:1}",
    "a=(1 2 3); i=1; echo ${a[i]}",
    "declare -i n=5; n+=1; echo $n",
    "let n=2*3; echo $n",
    "x=3; y=x; echo $((y + 1))",
    "let i=$i+1",  # a value from another variable's: judged by that one's
    "n=0; n=$((n+1)); m=$n; echo $((m * 2))",
    'n=5; m="${n}"; (( m > 1 )) && echo many',
    "rc=$?; exit $rc",  # always a number
    "n=${#HOME}; echo $((n + 1))",
    "(( $# > 0 )) || echo none",
    "x=name; [[ -v $x ]] && echo set",
    "[[ -v HOME ]] && echo set",
    "v=docs; echo ${(e)v}",
    "x=n; n=4; echo ${!x}",
    # a value with a substitution or a backtick that nothing evaluates again
    "msg='fix `foo` in docs'; printf '%s\\n' \"$msg\"",
    "msg='use $(pwd) here'; echo \"$msg\"; n=1; (( n > 0 ))",
    "note='run `ls`'; echo $note; echo $((1 + 2))",
    "x=$(git rev-parse HEAD); echo ${x:0:7}",
    'read x; n=$((n+1)); grep -c -e "$x" docs/a.md',  # -e: a read pattern is never an option (#1036)
    # no arithmetic at all: a quoted message with the word "let" and backticks in it (a run's note, 2026-12)
    "printf '%s\\n' 'we let it run: set `\"on\": true` in `~/.cfg/x.json`.' > docs/note.md",
    # review round 1: line numbers from a pattern with escapes, an array's indices, quoted builtins on literals
    'f=docs/a.md; n=$(grep -n "^- \\[ \\] \\[#X\\]" $f | head -1 | cut -d: -f1); sed -n "$((n+1)),$((n+3))p" $f',
    'arr=(a b c); for i in "${!arr[@]}"; do echo "$i ${arr[$i]}"; done',
    "'let' i=1+2; echo $i",
    "declare -a a=([0]=x [1]=y); echo ${a[1]}",
    'a=([2]=x); i=2; echo "${a[i]}"',
    'declare -A m=([key]=v); echo "${m[key]}"',
    'n=$(grep -c "^- \\[ \\]" docs/a.md); echo $((n + 1))',
    # the 50-run replay of #1017: a double-quoted pattern with escaped characters, counted, then arithmetic (main's
    # pattern word refused the backslash), and a single-quoted one whose count a test reads
    'n=$(grep -c "a\\.b\\\\s" docs/a.md); echo $((n+1))',
    "n=$(grep -c 'x\\.y' docs/a.md); [ $((n+1)) -gt 1 ] && echo ok",
    "n=$(grep -c -e '-x' docs/a.md); echo $((n + 1))",
    "n=$(grep -c -- '-x' docs/a.md); echo $((n + 1))",
    "v=docs; echo ${~v}/*.md",
    "setopt globsubst; v='docs/*.md'; echo $v",
    "setopt promptsubst; print -P '%F{red}done%f'",
    # review round 3: an option named outside its setter, or turned off, and a prompt with a plain expansion
    "grep -rn GLOB_SUBST docs; sha=$(git rev-parse HEAD); echo $sha",
    "setopt noglobsubst; v=$(git rev-parse HEAD); echo $v",
    "echo 'setopt promptsubst'; v=$(git rev-parse HEAD); print -P \"$v\"",
    "PS4='+ ${LINENO}: '; set -x; echo hi",
    "declare -a 'a=([0]=x [1]=y)'; echo ${a[1]}",
    "declare 'msg=use $(pwd) here'; echo \"$msg\"",
    # review round 4: refs a prompt keeps literal, a prompt from a plain value, and options that stay off
    "PS4='+ $x: '; set -x; echo hi",
    'x=hello; PS4="$x> "; set -x; echo hi',
    "set -euo pipefail; echo ok",
    "emulate -L zsh; v=$(git rev-parse HEAD); echo $v",
    # review round 5: numbers in a prompt, env's own arguments, shells that aren't interactive or aren't fed
    'x=1; PS4="+ $? $# $$: "; set -x; echo hi',
    "env FOO=bar grep -c 'a=b' docs/a.md",
    "bash -c 'echo hi' <<< x",
    "echo x | bash -s",
    "bash -i -c 'echo hi'",
    "precmd_functions+=(myhook)",
    # review round 6: a shell given -c shows no prompt; env's option values; names that only start like a shell's
    "echo x | grep y; bash -i -c 'echo hi'",
    "echo x | grep y; zsh -i -c 'echo hi'",
    "bash -ic 'echo hi' <<< x",
    "echo x | sh -i -c 'echo hi'",
    "env -u X FOO=bar grep -c 'a=b' docs/a.md",
    "env -C docs ls",
    "env -S 'FOO=1 ls' docs",
    "env -S 'git log -n 5'",
    "env -uS ls docs",
    "sha256sum docs/a.md < docs/a.md",
    "shasum -a 256 < docs/a.md",
    # review round 7: env and shells reached through runners, with nothing to hide; HOME read, not set
    "/usr/bin/env FOO=1 ls docs",
    "exec env FOO=1 ls docs",
    "timeout 5 env LC_ALL=C sort docs/a.md",
    "/usr/bin/env python3 -c 'print(1)'",
    "timeout 5 bash -c 'echo hi' <<< x",
    "nice -n 5 make test",
    "xargs -n 1 echo < docs/a.md",
    "echo $HOME; grep x docs/a.md | bash -i -c 'echo hi'",
    # review round 8: env or a shell's name as text, an env that sets nothing, and HOME's name inside another
    "grep env docs/a.md",
    "x=a; [[ $x == env ]] && echo y",
    "t=5; timeout $t env bash -c 'echo hi'",
    "echo x | grep bash -i",
    "which bash",
    "arch -arm64 env FOO=1 make test",
    "find docs -name '*.md' -exec env LC_ALL=C grep -l x {} +",
    "HOMEBREW_NO_AUTO_UPDATE=1 brew list | bash -i -c 'echo hi'",
    # review round 9: a shell's name as a text program's operand, with that program's own -i; env as a program
    "git log --grep bash -i | head",
    "git log -S bash -i | cat",
    "ugrep bash -i docs | head",
    "lsof -c bash -i | head",
    "env | grep PATH",
    "command env | grep PATH",
    "printf '%s\\n' a b | xargs -I{} echo {}",
    "printf '%s\\n' docs/a.md | xargs -I{} env LC_ALL=C wc -l {}",
    # review round 10: env as an operand (a virtualenv folder, a file, a name to look up) or a text program's word
    "python3 -m venv env",
    "ls env",
    "du -sh env",
    "ls -l /usr/bin/env",
    "brew info env",
    "which env",
    "type env",
    "man env | head",
    "echo env 'PS4=hi'",
    "printf '%s\\n' env 'A=$(date)'",
    "git log --grep env -i | head",
    "cat docs/a.md | grep env",
    "arch -arm64 make test",
    "arch -e FOO=1 -arm64 make test",
    # review round 11: a pipe after env feeds only what follows it; arch with no built value
    "sudo env | grep X",
    "ls env | head",
    "du -sh env | sort -h",
    "echo a || ls env",
    "command arch -x86_64 make test",
    # review round 12: a program word a variable gives a literal name; an `env -S` program that runs nothing from input
    'f=docs/a.md; cmd=ls; $cmd "$f"',
    'f=docs/a.md; g=git; $g log -n 5 -- "$f"',
    'PY=python3; $PY -c "print(1)"',
    "env -S 'nice ls' docs",
    # review round 13: a loop over literal names; a command substitution in arithmetic
    'f=docs/a.md; for c in ls wc; do $c "$f"; done',
    'f=docs/a.md; "$PWD/run.sh" "$f"',
    "n=$(( $(date +%s) - 5 )); echo $n",
    "x=$(( ( $(date +%s) - $(date +%s) ) / 86400 ))",
]


@pytest.mark.parametrize("command", ALLOWED)
def test_ordinary_arithmetic_stays_allowed(home: Path, command: str) -> None:
    assert _run(home, command) is None, command


def test_an_unread_value_in_arithmetic_keeps_the_path_reason() -> None:
    # review round 1: the eval-sink label replaces PATH_FORM's only for a value that holds code as written
    assert _escape(OTHER_RULES[0]) == live_run.PATH_FORM


def test_a_long_test_is_read_in_linear_time() -> None:
    """review round 1: the `-v` test pattern backtracked quadratically (32 KB took seconds). The backtracking is in
    the C regex engine, where nothing counts it, so the check is the growth on one runner, not a clock: ten times the
    text takes about ten times as long, not a hundred. Each size is timed as its fastest of five runs, the two sizes
    taken in turn so a busy moment on a shared CI runner slows both, with the garbage collector off (a collection
    costs what the whole test process holds, not this input). The time is this thread's CPU time, not the wall clock:
    CI runs more test workers than its runner has cores, and only the large size is long enough to be charged the
    waits for one, which took this linear pass to 42 times on main (#921; test_kb_read_gate_command_after_test's
    ``_ended_tests_seconds`` has the measurements). The bound, 30 times, leaves a linear pass three times its growth
    for noise, and a quadratic term that costs even half the linear pass at the small size (measured near 40 times)
    lands over it. The small text takes about 10 ms on a laptop: at 2 ms, a runner's slow stretch can outweigh the
    10 ms slack."""
    texts = {size: "[ " * size for size in (800000, 8000000)}
    best = dict.fromkeys(texts, float("inf"))
    gc.collect()
    enabled = gc.isenabled()
    gc.disable()
    try:
        for _ in range(5):
            for size, text in texts.items():
                started = time.thread_time()
                live_run._eval_reads(text)
                best[size] = min(best[size], time.thread_time() - started)
    finally:
        if enabled:
            gc.enable()
    small, large = best[800000], best[8000000]
    assert large < 30 * small + 0.01, (small, large)
    assert large < 30  # a backstop for a hang only


def test_the_deny_says_what_to_do_instead(home: Path) -> None:
    reason = _denied(_run(home, SINKS[0]))
    assert "arithmetic" in reason and "literal" in reason
    assert GLOB not in reason and "priya" not in reason  # the form, never the command
