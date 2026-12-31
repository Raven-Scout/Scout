---
name: scout-dream
description: Launch a Scout dreaming session as a background process. Processes feedback, does KB deep work, and works on wishlist items. A one-off run that belongs to no schedule.
---

Launch a SCOUT dreaming session as a background process on this machine.

Do the following steps:

1. Run `~/Scout/scripts/scoutctl schedule run-once dreaming`. It starts the dreaming session in the background as a one-off run that belongs to no schedule (no schedule's wait between runs or next start changes, and the scheduled dreaming run still runs) and prints `started: dreaming-oneoff (pid N)`.
   - If it fails with `failed: …`, nothing started: tell the user the reason it gives (a run is already going, or a usage limit is holding runs) and stop.
   - If scoutctl says it has no `run-once` command (an older engine), run `nohup bash ~/Scout/run-dreaming.sh > /dev/null 2>&1 &` instead and capture the PID.

2. Find the most recent log file: `ls -t ~/Scout/.scout-logs/dreaming-*.log | head -1`

3. Report to the user:
   - Confirm the dreaming session is running and show the PID
   - Show the log file path so they can tail it if they want: `tail -f <log_file>`
   - Remind them that dreaming typically takes 10-15 minutes and covers: feedback processing (useful and not useful marks, Slack reactions and replies), KB deep work (file scoring and targeted improvements), wishlist items, and a summary message when done, if Slack or Telegram is connected.
