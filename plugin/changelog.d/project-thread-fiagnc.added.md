- **Say what was useful without Slack: `scoutctl feedback`** (`engine/scout/item_feedback.py`). `scoutctl feedback
  useful|not-useful --by-id A1B2 [--note "why"]` marks a briefing item, `--briefing` the whole briefing, `clear` takes a
  mark back, and `list` shows them. The next dreaming run reads the new marks and learns from them as it does from Slack
  reactions. Marks are the owner's: a scheduled run can read them but not make one.
- **A desktop notice when a briefing is ready** (`engine/scout/briefing_notice.py`, `templates/run-scout.sh.tmpl`), with
  up to three open 🔴 and 🟡 items, for vaults where no summary goes to Slack or Telegram. `notify.desktop_briefing` in
  `scout-config.yaml` turns it on for everyone (`always`) or off (`never`). A task that names a private note, or has one
  behind it, never shows, and when that can't be checked no task does.
