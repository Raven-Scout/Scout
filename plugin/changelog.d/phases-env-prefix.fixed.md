- **The brains name one plain command where they gave runs a shell script** (#545). A permission rule matches a
  command by its words, so `Bash(scripts/*)` grants `scripts/git-safe-commit.sh …` but not
  `SCOUT_LINT_OVERRIDE=… scripts/git-safe-commit.sh …`, and no rule grants a `VAR=$(…)` line, a loop or an `if`
  block. Each refusal costs a run turns. Now: `scripts/git-safe-commit.sh --lint-override "<why>" …`; the
  helper also sets the vault's git identity, which was Step 0's `if` block; `scripts/scout-tz.sh local <iso>`
  converts a connector timestamp to the display zone (it was `TZ="$(scripts/scout-tz.sh)" python3 -c …`);
  `scoutctl action-items check-continuity` is the count-guard, a 17-line script before; the GitHub scan reads
  recent PR comments in one `gh api` call instead of a `while read` loop; and `write-session-cost.sh` takes its
  type from the runner when called with no arguments. A new test fails any phase command with an environment
  prefix, a variable assignment, a loop, an `if` block or a `${…}` expansion.
