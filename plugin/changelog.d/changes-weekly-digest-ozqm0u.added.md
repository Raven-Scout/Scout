- **A weekly Slack DM says what Scout changed about itself, and whether it helped** (`engine/scout/changes/digest.py`,
  `phases/connectors/slack.md`). The first briefing or consolidation of the week sends "What Scout is working on" for
  the last full Monday to Sunday: how much you used Scout, what is being tested, what shipped, what was learned and
  what is next. It goes once, on Monday or by Wednesday if Monday's run never happened, and a week with nothing to say
  sends nothing. It leaves out anything that names a private note, without saying so. A vault whose wrap doesn't go to
  Slack gets none. New options: `scoutctl changes digest --weekly [--sent]`, `--surface <where>` and `--weeks <n>`.
