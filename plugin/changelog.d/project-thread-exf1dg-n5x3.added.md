- A scheduled briefing or consolidation is now checked by Scout itself before its message goes out, whatever its
  instructions say. When `scoutctl action-items precommit` fails, the Slack or Telegram message is held, at most
  twice, for the run to fix today's list. After that it goes out and says what is still wrong. A message still held
  when the run ends is sent to Telegram, or a desktop notification points to the list. If the checks can't run, the
  message is never held.
- `scoutctl notify telegram` exits 8 when a briefing's message is held.
