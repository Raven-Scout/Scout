- **Scheduled runs can no longer have a search or a pager run files as programs** (`engine/scout/kb/file_runners.py`).
  The KB read gate allowed `rg --pre bash PATTERN docs`, which runs every file it searches as a shell script, and
  `MANPAGER=bash man ./file` (or `man -P bash`, `PAGER=…`), which runs the rendered page: files the run may have
  written, run by a path the gate never reads. It now refuses ripgrep's `--pre` and `--hostname-bin` naming a shell,
  an interpreter or any program it can't read, a `RIPGREP_CONFIG_PATH` the command sets, ugrep's (and so the shell
  snapshot's `grep`'s) `--filter`, `--view`, `--config` and a `--pager` other than cat or less, `ug`, ag's and ack's
  `--pager`, ack's `--ackrc` and `ACK_*` variables, man's `-P`/`--pager`/`MANPAGER`/`PAGER`/`MANOPT`, `-H` and `-C`,
  the formatters macOS's man evals on the page (`NROFF`, `TROFF`, `TBL`, `EQN`, `PIC`, `REFER`, `VGRIND`, their
  per-language forms, `MANROFFSEQ`), less's `LESSOPEN`/`LESSCLOSE`/`LESSKEY*`, `MORE`/`LESS_IS_MORE` and a lesskey
  file or text (`-k`, `--lesskey-src`, `--lesskey-file`, `--lesskey-content`, `XDG_CONFIG_HOME`). It also refuses
  these programs after a `.` or `source` earlier in the same command, however it is spelled (in an `if` or `while`
  condition, after `!` or an assignment, quoted or escaped, or from a variable), or anywhere in a command with a loop,
  a trap or a function, which may run the source first; since the file may set any of those variables. Every argument
  before `--` must be a plain word: quoted text, a literal option (judged as it is), or a word whose expansion can't
  start with `-` (`docs/*.md`, `"docs/$X"`, `docs/{a,b}.md`). A variable, a command's output, `~`, a bare glob
  (`*.md`), a brace list or class that may start with `-` (`{--pre=bash,x}`, zsh's `{-}`) or an extended or ksh glob
  that may (`^x`, `a#`, `!(a)`) is refused, and the message says to pass `--` before such files (`rg x -- "$X"`). A
  variable stays allowed (`F=docs/a.md; grep -n x "$F"`, `"$D/a.md"`) when each assignment to it is a plain literal on
  its own at the top of the command, nothing else in it can set the variable (a setter naming it, `(( X = … ))`,
  `${X:=…}`, `eval`, `source`, a command word built as it runs, a shell's `-c`) and the shell never sets it itself
  (`OPTARG`, `REPLY`, `MATCH`, `IFS`, `HOME`, `BASH_COMMAND`, `RANDOM`, zsh's `path`), no name differing from it only
  by case is used (a tied pair), and the command holds no zsh syntax the scan doesn't split (`repeat`, `foreach`, `{ …
  } always { … }`, `if [[ … ]] { … }`); `IFS=… read` sets IFS for that command alone and is fine. A glob or brace list
  after the `=` of a value option that runs nothing (`grep -r --include=*.md`, `rg --glob=*.md`) stays allowed: every
  word it makes starts with that option. An unquoted `(` in a search's or pager's own command or a loop's list is
  refused: a ksh or zsh glob group (`!(a)`, `(a|-)x`) or a zsh glob qualifier (`docs/a.md(P:--pre=bash:)`,
  `(:s/…/…/)`), which add or rewrite words. The walk marks each word it rewrote a group in (a `(…)` after a reserved
  word or escaped separator in argument position is a group, and one read as a subshell but glued to more text is
  refused), so a quoted or escaped program name (`'rg'`, `\rg`) or a redirection (`2>&1`, `>|x`) can't hide one, and a
  here-document's body, another program's text (`python3 - <<'EOF'`) or quotes never count. A zsh glob qualifier with
  an `e` or a `+` in it, which may run code (`docs/a.md(e:cmd:)`, `*(+fn)`, `(oe:cmd:)`), or a `[…]` subscript of more
  than ASCII digits, `,` and `-` (`([v])`, `([٣])`: arithmetic that may run a command), is refused quoted or not, a
  ksh group with no `|` and an explicit `(#q…)` included (`?(e:cmd:)` is still qualifiers under KSH_GLOB); `NAME=(…)`
  counts as an array only for an ASCII name (the C locale reads `aé=(…)` as a pattern). A non-ASCII name before `=`
  where a command's name or assignments go (`é=1 rg …`) is refused, since which word runs depends on the locale. So is
  a word env sets that no shell would (`env a.b=1 =rg …`, `env -S 'a.b=1' rg …`), and a command's name that a zsh glob
  qualifier rewrites (`rgx(:s/x//) …` and `=rg(N) …` run rg), or a runner's option it rewrites (`nice -n gone(N) 5 rg
  …`); `find -exec` reads the runners it runs (`-exec nice env a.b=1 rg …`). `=(…)` is a process substitution only
  where a word starts (`docs/a.md~x=(…)` is a qualifier). `"$HOME"/…` is read like `~/…` when the command names HOME
  only to read it. A pattern option's value (`rg -e "$p"`) and a loop's own variable, set by nothing else in the
  command, also stay allowed: double-quoted over a folder's glob (`for f in docs/*.md; do grep x "$f"; done`), or
  unquoted over literal words. It refuses words xargs or parallel add, unless they land past a `--` (`xargs rg PATTERN
  --`), and counts ripgrep's `--no-config` only as an option. Both run gates now read Homebrew's `genv`, `gnice`,
  `gnohup`, `gtimeout`, `gstdbuf`, `gxargs` and `gtime` as the prefixes they are, and `busybox` or `toybox` before an
  applet as that applet. A plain decompressor (`--pre zcat`), a plain pager (`cat`, `less -R`) and an empty value stay
  allowed; `rg --pre ./script` is judged as that script's run. The hook's shell prefilter now hands every `man`,
  `less` and `more` call, a grep's `--filter`/`--pager`/`--view`/`--config`, and any mention of those variables to the
  gate, so forms that name no KB path (`man -Pbash ./x`, `LESSKEY=./k less x`) reach it at all.
