- **Runs see your open pull requests again** (`engine/scout/scripts/pre_session_data.py`,
  `phases/connectors/github.md`). Three calls asked `gh pr list` for `repository`, a field it doesn't have, so `gh`
  refused them and the pre-session list was always empty. They now use `gh search prs --author @me`, which also covers
  every repository instead of one; a run reads a PR's review status with `gh pr view`. A failed fetch now leaves a line
  in the run's log. A new test checks the fields every `gh … --json` call asks for.
