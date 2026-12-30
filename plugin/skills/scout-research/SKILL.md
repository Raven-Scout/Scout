---
name: scout-research
description: Launch a Scout research session as a background process. Goes outward — discovers new information about KB entities via web search, docs, and APIs, then integrates findings. A one-off run that belongs to no schedule.
---

Launch a SCOUT research session as a background process on this machine.

Do the following steps:

1. Run `S=~/Scout/scout/scripts/scoutctl; [ -x "$S" ] || S=~/Scout/scripts/scoutctl; "$S" schedule run-once research` (the wrapper is in `scout/scripts/` from layout v2 on, in `scripts/` before it). It starts the research session in the background as a one-off run that belongs to no schedule (no schedule's wait between runs or next start changes, and the scheduled research run still runs) and prints the agent runtime the run will use, then `started: research-oneoff (pid N)`. A one-off uses `agent_runtimes.default`, not the scheduled research run's own agent runtime, so tell the user which one it printed when it isn't `claude-code`.
   - If it fails with `failed: …`, nothing started: tell the user the reason it gives (a run is already going, or a usage limit is holding runs) and stop.
   - If scoutctl says it has no `run-once` command (an older engine), run `R=~/Scout/scout/runners/run-research.sh; [ -x "$R" ] || R=~/Scout/run-research.sh; nohup bash "$R" > /dev/null 2>&1 &` instead (the runner is in `scout/runners/` from layout v2 on, at the vault root before it) and capture the PID.

2. Find the most recent log file: `ls -t ~/Scout/.scout-logs/research-*.log | head -1`

3. Report to the user:
   - Confirm the research session is running and show the PID
   - Show the log file path so they can tail it if they want: `tail -f <log_file>`
   - Remind them that research sessions typically take 10-15 minutes and cover: selecting research targets from the queue and KB entities, deep web research, knowledge integration into entity files, and a Slack summary DM when done.
