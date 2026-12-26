---
phase: core
name: git-trailers
slot: setup
mode: [briefing, consolidation, dreaming, research]
requires: null
---

## Commits That Change {{INSTANCE_NAME}} Itself

**A commit to `phases.local/`, `scout/brain/SKILL.md`, `scout/brain/DREAMING.md`, `scout/brain/RESEARCH.md` or `scout/scripts/` is a change on the changes map**, tested for whether it helped. Commit each on its own, with the trailers as the message's **last paragraph**, after a blank line (anything after them, even one more line of prose, makes them ignored): `Scout-Change-Why:` (`pattern-<N>` for a mistake-audit pattern, `owner-ask:<Slack ts>` for {{USER_NAME}}'s message, `wishlist:<slug>` or `research:<slug>`) and `Scout-Change-Summary:` (what changed, one plain sentence of at most 120 characters). Optional `Scout-Change-Targets:`: comma-separated `pattern-<N>`s it should reduce, or `engagement` (at most one such change per run, and only when `scout/scripts/scoutctl changes due --json` shows `engagement_tests_running` is 0). A change to what {{INSTANCE_NAME}} may do on its own goes to `governance-pending/` instead (feedback processing, Step 1d). A rule of this vault's own goes in `phases.local/<KIND>/`, never into the assembled brain file: write it there, run `scout/scripts/scoutctl phases apply-local`, and commit both. Write the message in plain double quotes, each trailer on its own line; inside the quotes, never write `"`, `$`, a backtick or a backslash:

```bash
scout/scripts/git-safe-commit.sh "dreaming [HH:MM]: scout/brain/SKILL.md — re-query issue status before reporting it

Any explanation goes here, above the trailers.

Scout-Change-Why: pattern-<N>
Scout-Change-Summary: Briefings re-check an issue's status live before reporting it." phases.local/SKILL/20-recheck-status.md scout/brain/SKILL.md
```
