- **Short instructions for scheduled runs, off by default** (`phases/short/`). Briefings and catch-ups, the nightly
  runs and research can each follow a text that is a small fraction of the full one's length, which every run reads
  again on each turn. The rules for private notes and for what a run may do stay in it; the rules for rarer jobs are
  read only when needed (`scoutctl phases show <name>`).
  - `scoutctl phases use-short [daily|nightly|research]` switches and `scoutctl phases use-full` goes back. Both set
    `instructions.short` in `scout-config.yaml` and rebuild the brain files. Your rules in `phases.local/` stay, and a
    brain file you edited by hand is replaced only with `--replace-edited`, which saves a copy first. A run can't switch.
  - `scoutctl pre-session start-list` prints what a run must not miss (waiting messages, review requests, repeating
    tasks, your decisions, Lab comments, run health), so the run looks in one place instead of a dozen.
