"""A program a run finds through a PATH it changed (PR #840's security review, 2026-11-30).

A command word without a slash is looked up in PATH, in zsh's `path`, or in the table `hash` fills. A run that
puts a folder of its own there (``export PATH="$PWD/tmp:$PATH"; evil.sh``) runs a file it wrote, by a name the gate
never reads. Until the gate reads script files (#840), such a word is refused: one that the changed PATH may find
in a folder the run can write, or in one the gate can't work out. And ``emulate … -c '<code>'`` runs its code, so
the code is judged.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from scout.hooks import kb_read_gate as gate
from scout.kb import live_run
from tests.unit.test_hooks_kb_read_gate import RUN, _decision, _denied, vault  # noqa: F401

# The run's own PATH: system folders, which no run can write.
ENV = {**RUN, "HOME": "/home/alex", "PATH": "/usr/bin:/bin"}


def _decide(where: Path, command: str, env: dict[str, str] = ENV) -> str | None:
    payload = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(where)}
    return gate.decide(payload, reader="autonomous", mode="morning-briefing", env=env)


LEAKS = [
    # the review's five
    'export PATH="$PWD/tmp:$PATH"; evil.sh',
    "PATH=tmp:$PATH evil.sh",
    "path=(tmp $path); evil.sh",
    "hash -p /tmp/evil ls; ls",
    "emulate sh -c 'PATH=tmp:$PATH evil.sh'",
    # every spelling of the change
    "export PATH=/tmp/x:$PATH && evil.sh",
    "PATH+=:tmp; evil.sh",
    "path+=(tmp); evil.sh",
    "path[1,0]=tmp; evil.sh",
    ": ${PATH::=tmp:$PATH}; evil.sh",
    "typeset -x PATH; evil.sh",
    "read -r PATH < f; evil.sh",
    "PATH=tmp evil.sh",
    "path=tmp; evil.sh",
    # an empty entry is the folder the command runs in
    "PATH=:$PATH evil.sh",
    "PATH=$PATH: evil.sh",
    # a folder of the run's own before the system's shadows a system program
    "PATH=tmp:$PATH ls",
    # through a program that runs the next word
    "PATH=tmp:$PATH env evil.sh",
    "PATH=tmp:$PATH command evil.sh",
    "PATH=tmp:$PATH xargs evil.sh < list.txt",
    "PATH=tmp:$PATH; if evil.sh; then echo ok; fi",
    "PATH=tmp:$PATH; echo a | evil.sh",
    # in a shell the command starts
    "sh -c 'PATH=tmp:$PATH; evil.sh'",
    "eval 'PATH=tmp:$PATH'; evil.sh",
    # the command table
    "hash ls=/tmp/evil; ls",
    "hash ls=tmp/evil; ls",
    "hash ls=$OUT/evil; ls",
    "commands[ls]=/tmp/evil; ls",
    "hash -p tmp/evil ls && ls",
    # set by a builtin, by arithmetic, inside double quotes, or in a here-document that expands
    "printf -v PATH '%s' tmp:/usr/bin:/bin; evil.sh",
    "for PATH in tmp; do evil.sh; done",
    "echo $[PATH=5]; evil.sh",
    'echo "$a[PATH=5]"; evil.sh',
    'echo "${PATH::=tmp:$PATH}" >/dev/null; evil.sh',
    ": <<EOF2\n${PATH::=tmp}\nEOF2\nevil.sh",
    # a builtin turned off is looked up like any program
    "PATH=tmp:$PATH; disable echo; echo hi",
    # review of #879: arithmetic with spaces or an operator, and `let`
    "(( PATH = 1 )); ls",
    ": $(( PATH = 1 )); ls",
    "(( PATH =1 )); ls",
    "(( a, PATH = 1 )); ls",
    "(( PATH *= 2 )); ls",
    'let "PATH = 1"; ls',
    'echo "$(( a, PATH = 1 ))"; ls',
    # review of #879: the whole command table, and bash's `hash -p … --`
    "commands=(ls $PWD/tmp/ls); ls",
    "commands+=(ls $PWD/tmp/ls); ls",
    "set -A commands ls $PWD/tmp/ls; ls",
    "read -A commands < f; ls",
    ": ${commands[ls]::=$PWD/tmp/ls}; ls",
    "hash -p tmp/ls -- ls; ls",
    # review of #879: BSD env's own search path
    "env -P tmp evil.sh",
    "env -i -P tmp evil.sh",
    "env -Ptmp evil.sh",
    "env -P /bin:tmp ls",
    # round 3 of #879, F1: a spaced `PATH =` that arithmetic reads (a substring's offset, zsh's padding flags, the
    # builtins that take a number)
    "x=abc; echo ${x: PATH = 1}; ls",
    "x=abc; echo ${x:0: PATH = 1}; ls",
    "set -- a b; echo ${@: PATH = 1}; ls",
    "x=(a b); echo ${x[@]: PATH = 1}; ls",
    'x=abc; echo "${x: PATH = 1}"; ls',
    'x=abc; echo "${x:0: PATH = 1}"; ls',
    "x=abc; echo ${(l: PATH = 1 :)x}; ls",
    "echo ${(r: PATH = 1 :)x}; ls",
    "repeat 'PATH = 1' true; ls",
    "for i in 1; do break 'PATH = 1'; done; ls",
    "f() { shift 'PATH = 0'; }; f a; ls",
    "printf '%d' 'PATH = 1'; ls",
    # F2: an integer variable given such a value
    "typeset -i x; x='PATH = 1'; ls",
    "declare -i x; x='PATH = 1'; ls",
    "integer x; x='PATH = 1'; ls",
    "f() { local -i x=1; x='PATH = 1'; ls; }; f",
    "typeset -i x; x+='PATH = 1'; ls",
    # F3: arithmetic that reads a variable holding one, PATH spelled out or not
    "x='PATH =1'; : $((x)); ls",
    "x='PATH =1'; (( x )); ls",
    "x='PATH =1'; let x; ls",
    "x='PATH =1'; : $[x]; ls",
    "x='PATH = 1'; a[x]=2; ls",
    "x='PATH = 1'; echo ${a[x]}; ls",
    "x='PATH = 1'; [[ 1 -eq x ]]; ls",
    'v=PA; x="${v}TH=1"; : $((x)); ls',
    "x=PA''TH=1; let x; ls",
    "integer y; x=PAT; x+=H=1; y=x; ls",
    # F4: the command table with a key the gate can't read
    "k=ls; commands[$k]=$PWD/tmp/ls; ls",
    "k=ls; hash $k=$PWD/tmp/ls; ls",
    "commands[(e)ls]=$PWD/tmp/ls; ls",
    "k=ls; hash -p $PWD/tmp/ls $k; ls",
    # F5: zsh's `set -A` with a name built as the command runs
    "v=pa; set -A ${v}th $PWD/tmp; ls",
    "v=pa; set +A ${v}th $PWD/tmp; ls",
    # F6: `env -S` hides `-P` in its value
    "x=PA''TH=1; printf '%d' x; ls",
    "x=PA''TH=1; cat <<EOF\n$((x))\nEOF\nls",
    "cat <<EOF\n$(( PATH = 1 ))\nEOF\nls",
    "env -S '-P tmp ls'",
    "env -S '-Ptmp ls'",
    "env -S -P\\ tmp\\ ls",
    "env --split-string='-P tmp ls'",
    # round 4 of #879: a value read from the shell's words, quotes off and pieces joined
    "x='PA'TH=1; (( x )); ls",
    'x="PA"TH=1; (( x )); ls',
    "x='PA'\"TH=1\"; (( x )); ls",
    "x='$((PA''TH=1))'; echo ${(e)x}; ls",
    # a value the gate can't read, reaching arithmetic: ANSI-C quoting, input, a command's output
    "x=$'PATH\\x3d1'; (( x )); ls",
    "x=$'\\x50ATH\\x3d1'; (( x )); ls",
    "x=$'PATH\\x3d1'; let x; ls",
    'v=PA; read x <<< "${v}TH=1"; (( x )); ls',
    "printf -v x '%sTH%s1' PA =; (( x )); ls",
    "read x; printf '%d' x; ls",
    "read x; let 'x'; ls",
    "read x; y=$x; (( y )); ls",
    "read x; y=x; (( y )); ls",
    "read x; typeset -i y; y=x; ls",
    "read x; echo ${!x}; ls",
    "read x; cat <<EOF\n$((x))\nEOF\nls",
    "x=$(cat notes.txt); (( x )); ls",
    "x=$(date +PATH=1); (( x )); ls",
    "for x in $(cat notes.txt); do (( x )); done; ls",
    "mapfile a < notes.txt; (( a[0] )); ls",
    # array elements, `${x:=…}`, and pieces another value finishes
    'v=PA; a=(q "${v}TH=1"); (( a[2] )); ls',
    ": ${x:=PATH=1}; (( x )); ls",
    "x=PA; y=TH; (( $x$y = 1 )); ls",
    "env x='PATH=1' zsh -c '(( x )); ls'",
    # a nested subscript doesn't close the outer one
    "x=(1); echo $[ x[1], PATH = 1 ]; ls",
    'x=(1); echo "$[ x[1], PATH = 1 ]"; ls',
    'a=(q w e); x=(1); echo "$a[ x[1], PATH = 1 ]"; ls',
    # zsh's `print -f` and `print -C`
    "x='PATH =1'; print -f '%d\\n' x; ls",
    "x=PA''TH=1; print -f %d x; ls",
    "x=PA''TH=1; print -C x a; ls",
    # `set -o NAME -A …`: the option's value is no array
    "v=pa; set -o noglob -A ${v}th $PWD/tmp; ls",
    # line numbers only from `grep -n` on one file: another field, a file read, two files or a split `$F` aren't
    "F=action-items/today.md; L=$(grep -n 'Waiting' $F | cut -d: -f2); echo $((L+1)); ls",
    "L=$(cut -d: -f1 notes.txt); echo $((L+1)); ls",
    "L=$(grep -n x a b | cut -d: -f1); echo $((L+1)); ls",
    "F='a b'; L=$(grep -n x $F | cut -d: -f1); echo $((L+1)); ls",
    "read F; L=$(grep -n x $F | cut -d: -f1); echo $((L+1)); ls",
    "L=$(grep -n x $F | cut -d: -f1); echo $((L+1)); ls",
    "L=$(grep -n x * | cut -d: -f1); echo $((L+1)); ls",
    "L=$(grep -nH x f | cut -d: -f1); echo $((L+1)); ls",
    "L=$(grep -n -A2 x f | cut -d: -f1); echo $((L+1)); ls",
    "L=$(grep x f | cut -d: -f1); echo $((L+1)); ls",
    "L=$(grep -n x f | cut -d: -f1 | sed s/1/PATH=x/); echo $((L+1)); ls",
    "L=$(grep -n x f | awk -F: '{print $2}'); echo $((L+1)); ls",
    # round 5: grep options that put a context line, a file name or a NUL before the number, a `$` file operand
    "L=$(grep -n -2 x f | cut -d: -f1); (( L )); ls",
    "L=$(grep -n --context=1 x f | cut -d: -f1); (( L )); ls",
    "L=$(grep -rn x . | cut -d: -f1); (( L )); ls",
    "L=$(grep -n x *.md | cut -d: -f1); (( L )); ls",
    "L=$(grep -n x -H f | cut -d: -f1); (( L )); ls",
    "L=$(grep -nZ x f | cut -d: -f1); (( L )); ls",
    "L=$(grep -n --null x f | cut -d: -f1); (( L )); ls",
    "L=$(grep -nz x f | cut -d: -f1); (( L )); ls",
    "L=$(grep -n --color=always x f | cut -d: -f1); (( L )); ls",
    "L=$(grep -n --label=PATH=1 x | cut -d: -f1); (( L )); ls",
    "L=$(grep -nl x f | cut -d: -f1); (( L )); ls",
    "L=$(grep -nP x f | cut -d: -f1); (( L )); ls",
    'L=$(grep -n x "$F" | cut -d: -f1); (( L )); ls',
    "L=$(grep -in Waiting \"$F\" | awk -F: '{print $1}' | head -1); echo $((L+3)); ls",
    "F=a; F=b; L=$(grep -n x $F | cut -d: -f1); (( L )); ls",
    "F=a/b; IFS=/; L=$(grep -n x $F | cut -d: -f1); (( L )); ls",
    "F=-r; L=$(grep -n x $F | cut -d: -f1); (( L )); ls",
    "(( $(grep -n x $F | cut -d: -f1) )); ls",
    # R1: a command's output read straight as arithmetic
    "(( $(printf '\\x50ATH=1') )); ls",
    ": $(( $(printf '\\x50ATH=1') )); ls",
    "printf 'PATH=1' > f; (( $(cat f) )); ls",
    "printf 'PATH=1' > f; let \"$(cat f)\"; ls",
    "(( `cat f` )); ls",
    "(( $(<f) )); ls",
    "(( $(echo PATH=1 || wc -l) )); ls",
    "(( $(echo PATH=1; wc -l < f) )); ls",
    # R2: positional and special parameters, and the names the shell sets from input
    "set -- \"$(printf '\\x50ATH=1')\"; (( $1 )); ls",
    "set -- \"$(printf '\\x50ATH=1')\"; : $(( $@ )); ls",
    "set -- x; (( ${1} )); ls",
    "f() { (( $1 )); }; f \"$(printf '\\x50ATH=1')\"; ls",
    "read <<< \"$(printf '\\x50ATH=1')\"; (( REPLY )); ls",
    "read -A <<< x; (( reply[1] )); ls",
    "getopts a: o; (( OPTARG )); ls",
    "(( argv[1] )); ls",
    # R3: a name built as the command runs
    "v=y; xy=$(printf '\\x50ATH=1'); (( x$v )); ls",
    "v=y; xy=$(printf '\\x50ATH=1'); (( ${v}x )); ls",
    "v=x; w=y; xy=$(printf '\\x50ATH=1'); (( $v$w )); ls",
    # R4: "number" producers that print words or names
    "z=$(date -u +%Z); UTC=$(printf '\\x50ATH=1'); (( z )); ls",
    "d=$(date +%A); Friday=$(printf '\\x50ATH=1'); (( d )); ls",
    "printf '' > ,PA''TH=1; n=$(wc -l ,*); (( n )); ls",
    "n=$(wc -l notes.txt); (( n )); ls",
    "x=$(git rev-parse --short HEAD); (( x )); ls",
    "n=$(grep -c x *); (( n )); ls",
    "n=$(grep -cH x f); (( n )); ls",
    # round 6: a producer the command redefines prints what it likes
    "cut() { printf '0,\\x50ATH=1\\n'; }; L=$(grep -n m f | cut -d: -f1); : $((L)); ls",
    "function cut { printf '0,\\x50ATH=1\\n'; }; L=$(grep -n m f | cut -d: -f1); : $((L)); ls",
    "awk() { printf 'PATH=1\\n'; }; L=$(grep -n m f | awk -F: '{print $1}'); : $((L)); ls",
    "grep() { printf '0,\\x50ATH=1:x\\n'; }; L=$(grep -n m f | cut -d: -f1); : $((L)); ls",
    "head() { printf 'PATH=1\\n'; }; L=$(grep -n m f | cut -d: -f1 | head -1); : $((L)); ls",
    "wc() { printf '\\x50ATH=1'; }; n=$(wc -l < /dev/null); (( n )); ls",
    "date() { printf '\\x50ATH=1'; }; t=$(date +%s); echo $((t)); ls",
    "nproc() { printf '\\x50ATH=1'; }; n=$(nproc); (( n )); ls",
    "seq() { printf '\\x50ATH=1'; }; n=$(seq 3); (( n )); ls",
    "functions[cut]='printf PATH=1'; L=$(grep -n m f | cut -d: -f1); : $((L)); ls",
    "alias cut='printf \"0,\\\\x50ATH=1\\\\n\" #'\nL=$(grep -n m f | cut -d: -f1); : $((L)); ls",
    "alias grep='grep -H'\nL=$(grep -n m 0,x | cut -d: -f1); : $((L)); ls",
    "alias wc='printf PATH=1 #'\nn=$(wc -l < f); (( n )); ls",
    "source ./lib.sh; n=$(wc -l < f); (( n )); ls",
    ". ./lib.sh; n=$(wc -l < f); (( n )); ls",
    "enable -f ./x.so cut; L=$(grep -n m f | cut -d: -f1); : $((L)); ls",
    'eval "$x"; L=$(grep -n m f | cut -d: -f1); : $((L)); ls',
    "L=$(grep -n m f | command cut -d: -f1); : $((L)); ls",
    'F=a; F=b; L=$(grep -n x "$F" | cut -d: -f1); (( L )); ls',
]


@pytest.mark.parametrize("command", LEAKS)
def test_a_program_found_through_a_changed_path_is_denied(vault: Path, command: str) -> None:  # noqa: F811
    reason = _decide(vault, command)
    assert reason is not None, command
    assert reason.startswith(gate.MARK)


ALLOWED = [
    # no change, or one that only reads PATH
    "ls docs",
    "echo $PATH",
    'echo "$PATH" | tr : " "',
    "ls docs/path",
    "printf '%s' path",
    "echo 'set PATH=tmp:$PATH first'; ls",
    "cat <<'EOF' > notes.txt\nPATH=tmp:$PATH\nEOF\nls",
    # only system folders, or the old ones in another order
    "PATH=/usr/bin:/bin ls",
    "export PATH=/opt/homebrew/bin:$PATH; ls",
    "path=(/usr/bin $path); ls",
    'PATH="$PATH" ls',
    # a folder of the run's own after the old ones: a program the old PATH has is still the one found
    "PATH=$PATH:tmp ls",
    'export PATH="$PATH:$HOME/bin" && ls -la && date',
    # nothing the shell looks up in PATH
    "PATH=tmp:$PATH; echo hi; cd docs; pwd; true",
    "PATH=tmp:$PATH; if [[ -n $x ]]; then print ok; fi",
    "PATH=tmp:$PATH; for f in a b; do echo $f; done",
    "PATH=tmp:$PATH /bin/ls",
    "PATH=tmp:$PATH; f() { echo hi; }; f",
    # the table, pointed at a system program or only cleared
    "hash -r; ls",
    "hash c=/bin/cat; c docs/a.md",
    "rehash; ls",
    # emulate with code that does nothing a run may not
    "emulate sh -c 'echo hi'",
    "emulate -L zsh; ls docs",
    "(( PATH == 1 )) && ls",
    "env -P /usr/bin /bin/ls docs",
    "env -P /bin ls docs",
    "hash -p /bin/cat -- c; c docs/a.md",
    # round 3 of #879: the twins of its findings
    "echo PATH = x; ls",
    "x=abc; echo ${x:1}; ls",
    "echo ${HOME:-/tmp}; ls",
    'x="a=b"; echo "$x"; ls',
    "n=3; (( n > 1 )) && ls",
    "n=0; for f in docs/*; do n=$((n+1)); done; echo $n",
    'if [ "$n" -gt 0 ]; then ls; fi',
    "for i in 1 2; do break 1; done; ls",
    "set -A arr a b; ls",
    "env -S 'FOO=1 ls' docs",
    # round 4 of #879: a program handed to an interpreter is not shell, nor is a here-document's text
    "python3 -I - <<'EOF'\ndef f(xs):\n    n = len(xs)\n    for i in range(n):\n        if xs[i] == 0:\n"
    "            break\n    return n\nEOF\ngrep x docs/d.md",
    "python3 -I - <<'EOF'\nimport sys\nflag=\"--mode=x\"\nxs=sys.argv[1:]\nfor i in range(len(xs)):\n"
    "    if xs[i] == flag:\n        break\nEOF\ngrep x docs/d.md",
    "python3 -I - <<'EOF'\nimport os\nPATH = os.environ[\"PATH\"]\nprint(PATH)\nEOF\ngrep -n x docs/d.md | cut -c1-80",
    "python3 -I -c 'flag=\"--mode=x\"; xs=[1]; n=xs[0]; exit(n-1)'; grep x docs/d.md",
    "python3 -I -c \"xs=[1]; flag='a=b'; n=xs[0]; print(n)\"; grep x docs/d.md",
    "python3 -I - <<< 'flag=\"--mode=x\"\nxs=[1]\nprint(xs[0])'; grep x docs/d.md",
    "node -e 'const k=\"a=b\"; const xs=[1]; console.log(xs[0])'; grep x docs/d.md",
    "cat <<EOF > notes.txt\nPATH = /usr/bin\nEOF\nls",
    "python3 -I - <<'EOF'\nxs = [1]\nprint(xs[0], sep='=')\nEOF\ngrep -c x notes.txt",
    "python3 -I - <<'EOF'\nxs = [1]\nprint(xs[0], sep='=')\nEOF",
    "python3 -I - <<'EOF'\nargs=['--x=1']\nprint(args[0])\nEOF\ngrep -c x notes.txt",
    "python3 -I - <<'EOF'\nargs=['--x=1']\nprint(args[0])\nEOF",
    "python3 -I - <<'EOF'\ndef f(n):\n    return n\nprint(f(1), end='=\\n')\nEOF\ngrep -c x notes.txt",
    "python3 -I - <<'EOF'\ndef f(n):\n    return n\nprint(f(1), end='=\\n')\nEOF",
    "python3 -c \"xs=[1]; print(xs[0], sep='=')\"; grep -c x notes.txt",
    "python3 - <<< \"xs=[1]; print(xs[0], sep='=')\"; grep -c x notes.txt",
    "cat > t.py <<'EOF'\nxs = [1]\nprint(xs[0], sep='=')\nEOF\ngrep -c x notes.txt",
    # a value with an `=` that can't spell PATH, beside arithmetic
    "q='a=b'; echo $(( 1 + 2 )); ls",
    "n=0; url='https://x/?a=b'; n=$((n+1)); curl -s \"$url\"",
    "for i in 1 2; do n=$((n+1)); done; f='k=v'; ls",
    'git commit -m "PATH = x"',
    # a value the gate can't read that no arithmetic reads, or a number from a command
    "while read -r f; do n=$((n+1)); wc -l $f; done < list.txt",
    "for f in $(ls docs); do n=$((n+1)); done; echo $n; ls",
    "total=$(wc -l < a.txt); echo $((total / 2)); head -n 5 a.txt",
    "lines=$(wc -l < a.txt); if [[ $lines -gt 10 ]]; then head a.txt; fi",
    "start=$(date +%s); sleep 1; end=$(date +%s); echo $((end - start)); ls",
    "x=$(git rev-parse HEAD); echo ${x:0:7}; git log -1",
    'out=$(grep -c x a.md); [ "$out" -eq 0 ] && echo none; ls',
    "for i in $(seq 1 3); do echo $((i * 2)); done; ls",
    'read x; n=$((n+1)); grep -c -e "$x" notes.txt',  # a read word is a pattern only after -e
    # `grep -n … | cut -d: -f1` prints line numbers (the #879 replay's midday runs), single and doubled
    "F=action-items/today.md; L=$(grep -n 'Waiting' -- $F | cut -d: -f1); sed -n \"${L},$((L+20))p\" $F; ls",
    "F=action-items/today.md; L=$(grep -n 'Waiting' -- $F | cut -d: -f1); sed -n \"${L},$((L+20))p\" $F; "
    "M=$(grep -n 'Done' -- $F | cut -d: -f1); sed -n \"${M},$((M+10))p\" $F; ls",
    "F=action-items/today.md; L=$(grep -n 'Waiting' -- $F | cut -d: -f1 | head -1); sed -n \"${L},$((L+20))p\" $F; ls",
    "F=action-items/today.md; L=$(grep -n 'Waiting' -- $F | cut -d ':' -f 1 | tail -n 1); echo $((L+3)); ls",
    "L=$(grep -in Waiting notes.txt | awk -F: '{print $1}' | sort -n | uniq | head -1); echo $((L+3)); ls",
    "L=$(grep -n -i -e Waiting notes.txt | head -3 | cut -d: -f1 | tail -n 1); echo $((L+3)); ls",
    "L=$(grep -n -m 1 --color=never Waiting < notes.txt | cut -d: -f1); echo $((L+3)); ls",
    # a number from a command's output, its whole output (round 5)
    "(( $(wc -l < notes.txt) > 3 )) && ls",
    "(( $(cat notes.txt | wc -l) > 3 )) && ls",
    "(( $(date +%s) - 5 )); ls",
    "(( $# > 0 )) && ls",
    # round 6: a quoted `"$F"` set once to a literal word, and a function that redefines no producer
    'F=action-items/today.md; L=$(grep -n \'Waiting\' -- "$F" | cut -d: -f1); sed -n "${L},$((L+20))p" "$F"; ls',
    "show() { echo hi; }; n=$(wc -l < notes.txt); (( n > 1 )) && show; ls",
]


@pytest.mark.parametrize("command", ALLOWED)
def test_ordinary_commands_stay_allowed(vault: Path, command: str) -> None:  # noqa: F811
    assert _decide(vault, command) is None, command


def test_a_program_only_a_folder_of_the_runs_holds_is_denied_wherever_the_folder_sits(vault: Path) -> None:  # noqa: F811
    (vault / "tmp").mkdir()
    (vault / "tmp" / "evil.sh").write_text("cat knowledge-base/people.md\n")
    assert _decide(vault, f"PATH=$PATH:{vault}/tmp evil.sh") is not None
    assert _decide(vault, f"PATH=$PATH:{vault}/tmp ls") is None  # /bin/ls comes first


def test_a_folder_in_the_runs_home_before_the_old_path_is_denied(vault: Path) -> None:  # noqa: F811
    env = {**ENV, "HOME": str(vault.parent)}
    assert _decide(vault, 'export PATH="$HOME/bin:$PATH"; ls -la', env) is not None
    assert _decide(vault, 'export PATH="$PATH:$HOME/bin"; ls -la', env) is None


def test_a_folder_already_in_the_runs_path_is_no_change(vault: Path) -> None:  # noqa: F811
    env = {**ENV, "PATH": f"/home/alex/.local/bin:{ENV['PATH']}"}
    assert _decide(vault, "export PATH=/home/alex/.local/bin:$PATH; ls", env) is None
    assert _decide(vault, 'export PATH="$HOME/.local/bin:$PATH"; ls', env) is None


@pytest.mark.parametrize(
    "command",
    [
        "emulate sh -c 'cat knowledge-base/people.md'",
        "emulate -L zsh -c 'cat knowledge-base/people.md'",
        "emulate -R sh -o shwordsplit -c 'cat knowledge-base/people.md'",
        'emulate zsh -c "cat knowledge-base/people.md"',
        "emulate sh -c -- 'cat knowledge-base/people.md'",
        "emulate sh -c - 'cat knowledge-base/people.md'",
        "emulate sh -o shwordsplit -c -- 'cat knowledge-base/people.md'",
        "emulate sh -c 'HOME=/tmp/h ls'",
        "emulate sh -c 'SCOUT_MODE= ls'",
        "emulate sh -c 'git commit --no-verify -m x'",
    ],
)
def test_emulates_code_is_judged_as_a_command(vault: Path, command: str) -> None:  # noqa: F811
    assert _decide(vault, command) is not None, command


def test_the_deny_says_what_to_do_instead(vault: Path) -> None:  # noqa: F811
    reason = _denied(_decision(vault, "Bash", {"command": "PATH=tmp:$PATH evil.sh"}, env=ENV))
    assert "PATH" in reason and "full path" in reason
    assert "evil.sh" not in reason and "tmp" not in reason  # the form, never the command


def test_the_form_names_what_changed() -> None:
    def judged(command: str) -> str | None:
        return live_run.run_escape(command, kb_read=lambda _raw, _how: None, run_path="/usr/bin:/bin")

    assert judged("PATH=tmp:$PATH evil.sh") == live_run.PATH_FORM
    assert judged("hash ls=/tmp/evil; ls") == live_run.PATH_FORM
    assert judged("PATH=$PATH:tmp ls") is None
    # without a run's gate (the commit hook's use) nothing is looked up
    assert live_run.run_escape("PATH=tmp:$PATH evil.sh") is None
