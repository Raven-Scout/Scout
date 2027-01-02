# Scout and Windows, checked on Windows

`.github/workflows/windows-check.yml` runs these on GitHub's `windows-2025` machines. No Claude account and no spend:
`model.py` stands in for the model and answers with one scripted tool call.

- `native.py`: Scout has no Windows version, but its plugin can be installed there. The plugin must leave an ordinary
  Claude Code session alone, with Git for Windows and without it.
- `wsl.sh` and `wsl_view.py`: Scout in WSL 2, set up as `docs/windows-wsl.md` says. Whether cron keeps going after the
  last window closes, and whether a sandboxed run can reach Windows' files or programs.

GitHub's machines are Windows Server, start fresh and have nobody signed in. So sleep, sign-in, the startup folder and
days of real runs still need a person's Windows computer.
