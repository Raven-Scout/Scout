- **The KB read gate sees every command `find` and `fd` run, and code options the shell builds** (follow-up to #1036).
  A quoted `'\;'` ended an `-exec` for the gate but not for find, so `find docs -exec rg '\;' --pre bash x docs \;`
  passed; where macOS find ends one at `';x'` and bfs doesn't, both readings are judged, and fd's `-Hx cmd`, `-xcmd`
  and `--exec=cmd` are read. It also refuses an action of find or fd that the shell builds (`{-exec,rg}`, `-exe?`,
  `-exec(N)`, `E=-exec; find docs $E …`), a glob qualifier or brace list where the options of a shell, an interpreter,
  awk, sed or make go (`sh gone(N) -c '…'`, `sh {-c,'…'}`), and zsh's `~r` as a command (`r=/bin/rg; ~r …`).
