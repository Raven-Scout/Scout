---
name: scout-briefing
description: Launch a Scout briefing session as a background process. A one-off run that belongs to no schedule, so no schedule's timing changes.
---

Launch a SCOUT briefing session as a background process on this machine.

Do the following steps:

1. Run `~/Scout/scripts/scoutctl schedule run-once briefing`. It starts the briefing in the background as a one-off run that belongs to no schedule (no schedule's wait between runs or next start changes) and prints `started: briefing-oneoff (pid N)`.
   - If it fails with `failed: …`, nothing started: tell the user the reason it gives (a run is already going, or a usage limit is holding runs) and stop.
   - If scoutctl says it has no `run-once` command (an older engine), run `nohup bash ~/Scout/run-scout.sh > /dev/null 2>&1 &` instead and capture the PID; that run picks briefing or consolidation from the time of day.

2. Find the most recent log file: `ls -t ~/Scout/.scout-logs/scout-*.log | head -1`

3. Report to the user:
   - Confirm the briefing session is running and show the PID
   - Show the log file path so they can tail it if they want: `tail -f <log_file>`
   - Remind them that briefing runs typically take 10-15 minutes and cover: calendar scan, Gmail, Slack, Linear, GitHub PRs — producing a fresh action-items file and updating the knowledge base. It is a full briefing whatever the time or day.
