- **The KB read gate sees every command `find` and `fd` run, and code options the shell builds** (follow-up to #1036).
  A quoted `'\;'` ended an `-exec` for the gate but not for find, so `find docs -exec rg '\;' --pre bash x docs \;`
  passed; every place an `-exec` may end (`'\;'`, and macOS find's `';x'`) is now judged, and fd's `-Hx cmd`, `-xcmd`
  and `--exec=cmd` are read. It also refuses an action of find or fd that the shell builds (`{-exec,rg}`, `-exe[^d]`,
  `-exec(N)`, `E=-exec; find docs $E …`), a word where the options of a shell, an interpreter, awk, sed or make go that
  hides or becomes one (`sh gone(N) -c '…'`, `sh {-c,'…'}`, `sh ?c '…'`, `E='?c'; sh $E '…'`, `sh gone* -c '…'` under
  `nullglob`), and zsh's `~r` as a command (`r=/bin/rg; ~r …`). A value stays a value: `find docs -mtime -$N`,
  `make -j$N` and `awk -F[,:] …` pass.
