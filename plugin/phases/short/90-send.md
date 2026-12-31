---
phase: short
name: slack-message
slot: notification
mode: [briefing, consolidation, dreaming, research]
requires: slack
---

### Slack Notification

A direct message to {{USER_NAME}} (`{{USER_SLACK_ID}}`), also when Telegram gets one. Write it to `.scout-cache/outbound-draft.md`, check it with `scripts/scoutctl kb check-outbound .scout-cache/outbound-draft.md --surface slack`, and send it only if that succeeds. If a second try is refused too, send only the lines that passed. If the check can't run, send nothing to Slack and say so in today's list. Link today's list as `<obsidian://open?vault={{INSTANCE_NAME}}&file=action-items%2Faction-items-<YYYY-MM-DD>|Today's list>`. After it is sent: `scripts/scoutctl engagement record dm-sent --surface slack-dm --ref <the message's ts>` (skip it when no `ts` came back).

---
phase: short
name: telegram-message
slot: notification
mode: [briefing, consolidation, dreaming, research]
requires: telegram
---

### Telegram Notification

The same message to {{USER_NAME}}'s own chat, also when Slack gets one. This one may name private things.

```bash
scoutctl notify telegram --tier info --parse-mode html --body-file - <<'SCOUT_WRAP'
<b>Today:</b> …
SCOUT_WRAP
```

`--tier action_required` when something can't wait. Only `<b> <i> <code> <a href="https://…">`; write `&`, `<` and `>` in other people's text as `&amp;`, `&lt;` and `&gt;`. If it fails, say so in your last words, and don't send its text to Slack.

---
phase: short
name: finish
slot: finish
mode: [briefing, consolidation, dreaming, research]
requires: null
---

## Last

Run `scripts/write-session-cost.sh`. Then one or two sentences on what you found and changed.
