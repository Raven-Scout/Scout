---
name: scout-consolidation
description: Launch a Scout consolidation session as a background process. Runs a lighter delta scan — captures what changed since the last run and updates action items and KB. A one-off run that belongs to no schedule.
---

Launch a SCOUT consolidation session as a background process on this machine.

Do the following steps:

1. Run `~/Scout/scripts/scoutctl schedule run-once consolidation`. It starts the consolidation in the background as a one-off run that belongs to no schedule (no schedule's wait between runs or next start changes) and prints `started: consolidation-oneoff (pid N)`.
   - If it fails with `failed: …`, nothing started: tell the user the reason it gives (a run is already going, or a usage limit is holding runs) and stop.
   - If scoutctl says it has no `run-once` command (an older engine), run `nohup bash ~/Scout/run-scout.sh > /dev/null 2>&1 &` instead and capture the PID; that run picks briefing or consolidation from the time of day.

2. Find the most recent log file: `ls -t ~/Scout/.scout-logs/scout-*.log | head -1`

3. Report to the user:
   - Confirm the consolidation session is running and show the PID
   - Show the log file path so they can tail it if they want: `tail -f <log_file>`
   - Remind them that consolidation runs are lighter than morning briefings — they scan for deltas since the last run (new Slack messages, new calendar events, email sent, GitHub PRs) and update the existing action items file and KB accordingly.
