- **A scheduled run can't hide a KB read in a value the shell evaluates again** (`engine/scout/kb/live_run.py`,
  `engine/scout/hooks/kb_read_gate.py`). Arithmetic reads a variable's value as an expression and bash expands an
  array subscript in it, so `x='a[$(cat <glob for a KB note>)]'; echo $((x))` ran the `cat` while the gate read it as
  quoted data; `(( x ))`, `let`, an integer variable, `[[ $x -eq 0 ]]`, `${b[x]}`, `${s:x}` and `a=([x]=1)` did the
  same, with the builtin's name or option quoted too (`'let'`, `declare '-i'`, `declare -a 'a=([x]=1)'`); zsh
  evaluates `x='$(…)'` in arithmetic itself; zsh's `${(e)v}`, `${(%)v}`, `${~v}` (nested too), `$v` under GLOB_SUBST
  (a glob qualifier `*(e.…)` runs code) and `print -P` under PROMPT_SUBST, bash's `${!x}` and `${v@P}`, and
  `[[ -v $x ]]` read a value again outside it; a prompt runs its value (`PS4='$(…)'; set -x`, or `PS4=$x`, which
  stores x's text, or `PS4=$1`), under any spelling of the name (`$'PS\x34'`, `env -u X 'PS4=…'`, and an `env`
  word the gate can't place, such as an `env -S '…'` that starts a shell, sets a prompt or expands, counts as one, and
  the program an `env -S` value runs is judged like any command (`… | env -S 'nice xargs env'`);
  `env -S 'FOO=1 ls'` passes; `env` counts by its path or escaped, and wherever it stands in a command,
  behind `exec`, `timeout`, `arch`, `find -exec` or a word built as the command runs; an env `xargs` feeds its words
  from input counts as one too, however the input reaches it (`|&`, a group, a process substitution, a coprocess, a
  function called later; `env` as a folder or a name, `ls env`, `sudo env | grep X`, `python3 -m venv env`, passes), and so do a
  quoted `PS4=…`, `PROMPT_COMMAND=…` or other name a shell reads, whatever program takes it (`sudo 'PS4=…' bash`), an
  exported bash function (`BASH_FUNC_x%%=…`) and an `arch -e` value built as the command runs, wherever `arch` stands, after an option
  built as the command runs, or named by a variable (`a=arch; $a -e "$x"`), a loop, pieces of variables or an array;
  a command whose program is built from variables counts as possibly env or arch, and `for c in ls wc; do $c "$f"`
  passes); an interactive bash
  runs `PROMPT_COMMAND`, now walked like a trap's command; and zsh's `functions[precmd]=$v` and hook arrays built
  from values name code the gate never sees. A run can't start an interactive bash or zsh (`-i`, `-o interactive`)
  that reads commands from a here-string, a here-document, a pipe or a file: its prompts and hooks run around them.
  One given `-c` runs that string with no prompt and still passes (`bash -i -c '…'`), unless it is given a startup
  file (`--rcfile /dev/stdin`, or `ENV`, `ZDOTDIR` or `HOME` named in the command); `bash "$f"` with `f` only ever
  a script's path runs that script, and a `$(ls … | head -1)` feeds no shell outside it. A shell by a versioned name
  (`bash5`, `zsh-5.9`) counts as one, and the hook's shell pre-filter now sends it to Python (`hooks/prefilter.sh`). The zsh options
  count only as `setopt`, `set -o`, `emulate` (and its `-o`), `zsh -o` or `options` set them, and a name built as
  the command runs counts as on. Now the gate denies a command in which arithmetic or one of those expansions reads, by name or through another
  variable's value, a variable whose value holds a `$`, a backtick, a process substitution or a code-running glob
  qualifier as written, or one the gate can't read (a command's output but for a number, `read` input); and
  arithmetic on a command's output or a positional parameter. Variables don't outlive a Bash call, and a value
  carried in a file comes back as one the gate can't read. grep's count is no number once the command names
  `GREP_OPTIONS`. Counters (`let i=$i+1`), array indices (`${!a[@]}`), literal numbers and numbers from `wc -l`,
  `grep -c` or `date +%s` stay allowed, and line numbers from a grep pattern with escapes (`"^- \[ \]"`) now pass the
  PATH rule too; in 50 recent runs the one command that rule refused now passes, and none is newly denied.
