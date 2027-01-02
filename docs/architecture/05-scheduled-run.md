# Dynamic view — one scheduled run

> **Historical — describes plugin version 0.9.0, and is not kept up to date.**
> Since then Scout became one repo for the plugin (`plugin/`) and the macOS app
> (`apps/macos/`), and the engine grew well past these diagrams. For the current
> truth read the code, the root `CLAUDE.md` and `plugin/CLAUDE.md`,
> `plugin/README.md`, and `plugin/CHANGELOG.md` for what changed after 0.9.0.

What happens between a launchd tick and the wrap-up DM for a weekday morning
briefing. The same shape applies to consolidation, dreaming and research runs;
the differences are the runner script, the brain file and which pre-session
hooks run. Steps are numbered on the arrows; the notes below expand each one.

```mermaid
C4Dynamic
  title Scout - a scheduled morning briefing, tick to wrap-up

  ContainerDb(state, "Operational state", ".scout-state, .scout-logs", "schedule.yaml, last-fire.json, usage-tracker.jsonl, session-tokens.jsonl, connector-calls, run logs")
  Container(tick, "scoutctl schedule tick", "engine, schedule_tick.py", "flock, evaluate triggers, index last fires, pick one due slot by priority, probe api.anthropic.com, spawn")
  Container_Ext(launchd, "launchd", "com.scout.schedule-tick, StartInterval 300")

  Container(engine, "scoutctl", "engine", "kb-pre-filter, pre-session data, session cc-cache, action-items materialize, budget check, backfill-prefixes, Stop hooks")
  Container(runner, "run-scout.sh", "vault runtime script", "session lock, budget gate, sign-in check, pre-session hooks, claude-with-retry, post-session bookkeeping")
  Container(session, "Scout session", "claude -p, opus, permission-mode auto, max-budget-usd", "Reads SKILL.md, follows the Run Modes row for the mode, cross-checks, writes the vault, commits, sends the DM")

  Container_Ext(cc, "Claude Code", "fires the Stop hooks in hooks.json when the session ends")
  ContainerDb(vault, "Vault", "git repo, including .scout-cache", "SKILL.md, knowledge-base, inbox.md, meetings, action-items, pre-session caches")
  Container_Ext(connectors, "MCP connectors and gh", "Slack, Calendar, Gmail, Drive, Linear, Granola, Fathom. GitHub via gh")

  RelIndex(1, launchd, tick, "every 5 min")
  RelIndex(2, tick, state, "slots, last fires")
  RelIndex(3, tick, runner, "spawn", "Popen, SCOUT_FORCE_MODE")
  RelIndex(4, runner, engine, "pre-session, gate, backfill", "scoutctl")
  RelIndex(5, engine, state, "caches, spend, telemetry")
  RelIndex(6, runner, session, "launch", "claude-with-retry.sh")
  RelIndex(7, session, vault, "read brain file, write, commit", "git")
  RelIndex(8, session, connectors, "query, cross-check, DM", "MCP, gh")
  RelIndex(9, cc, engine, "Stop hooks", "session-tokens, session-tool-log")
  RelIndex(10, runner, state, "cost row, run log", "usage-tracker.jsonl")

  UpdateLayoutConfig($c4ShapeInRow="3", $c4BoundaryInRow="1")
```

## Step notes

1. **Tick, not cron per slot.** launchd fires one job every 5 minutes. The
   dispatcher owns all slot logic: weekday match, `fires_at_local`,
   `missed_window_hours`, `on_miss` (`fire`, `collapse`, or the deprecated
   `skip`), `cooldown_minutes`, and one fire per tick ordered by slot type
   priority (briefing 50, consolidation 40, dreaming 30, research 20, manual 10).
   Losers are deferred to the next tick. Event triggers are evaluated first.
2. **The last-fire index is derived, not stored.** It is rebuilt from
   `usage-tracker.jsonl` and `session-tokens.jsonl` and cached in
   `.scout-state/last-fire.json`, keyed on their mtimes, so a fire is never
   double-counted and a missing cache is harmless. A fire is recorded when the
   run is spawned, so it does not say the run happened. The run ledger
   (`run-outcomes.jsonl`) does: inside the slot's missed window, a slot whose
   run lost the wait for the session lock or the writer lease, or failed before
   a session started (`auth_race`, `org_settings`, `start_timeout`), is offered
   again 10 minutes after that run ended, twice at most. A run whose runner died
   partway (a restart, a power cut) writes no row, so the tick writes it, as
   `interrupted`, once the session lock it left behind or a later boot shows that
   it died (`scout/lost_runs.py`). With no commits it is offered again like the
   others; with commits it is continued from them once, on what is left of its
   budget, and never started from the top. If its cost can't be read, it counts
   as its whole cap. A run you stop is left stopped, except after a force-quit
   (`kill -9`) or when the computer restarts before the next tick: neither can be
   told from a crash. A missed window also
   runs past midnight: a 22:00 slot with a 6-hour window stays due until 04:00.
   A window of 24 hours or more does not, or the slot would run at wake and again
   at today's target. A run that happened, Run now included, ends the offers.
3. **Offline means skip, not fail.** A 3-second TCP probe of
   `api.anthropic.com:443` (2 retries) precedes any spawn. If it fails the slot
   is skipped with `reason=network-offline` and nothing is recorded, so the slot
   stays eligible on the next tick. The runner is spawned detached with
   `SCOUT_FORCE_MODE` set to the slot key and `SCOUT_DATA_DIR` set to the vault,
   and the fire is recorded as a row in `usage-tracker.jsonl`.
4. **Pre-session hooks trade shell seconds for session tokens.** They run last
   before the session, after the cheap gates (`budget check`, the gate probe,
   the sandbox, the model) and a sign-in check, so a run that is skipped or
   can't sign in never pays for them (#922; `scoutctl run-start prepare`).
   `run-scout.sh` runs `hook kb-pre-filter`, `pre-session data`, `session
   cc-cache --hours 24` and `action-items materialize`, each writing one file
   into `.scout-cache/` (or ensuring today's action-items file exists) that the
   brain file tells the session to read instead of re-deriving. Each has a time
   budget (`run_start.hook_timeouts_s`); one that runs past it has its process
   group stopped and the run goes on with what it left from earlier runs, and
   the ledger row names it (`hook_timeouts`). Today's action-items file is the
   exception to "never pays": a run a gate skips, or whose login Claude
   rejected, still makes it, so no session or app surface sees a missing list.
   Hooks never block a run; failures fall back to live queries. After the
   session exits, the same edge carries `backfill-prefixes`.
5. **Budget is a gate, backoff is a memory.** `budget check` exits 1 when the
   rolling-window spend crosses `daily_budget × window/24 × skip_pct`, and 2
   when a `rate_limit` row or a non-zero exit sits inside the backoff window.
   A `rate_limit` row with `resets_at` (Claude Code named when its usage limit
   lifts, as a time or, for the weekly limit, a date and time) backs off until
   exactly then instead of for the window, and run health shows one
   `runs.paused` until it passes.
   Either non-zero result ends the runner with exit 0 and a log line.
6. **One `claude -p`, retried whole.** `claude-with-retry.sh` re-runs the entire
   invocation when the engine says another try can help: `scoutctl run-failure
   judge` (`scout/run_failure.py`, #937) reads the failed attempt's own output
   without the session's last message, and its exit code. A dropped connection,
   a 500 or 529 and a lid-close sleep are retried. A rejected or ended login
   stops immediately with remediation text, and so does a usage limit ("…
   limit · resets <time>"), which lifts hours later. An engine that doesn't
   answer is asked once more after the backoff; still no answer means no retry,
   and the run is recorded as `engine_unreachable`. The prompt is a literal
   string: read `SKILL.md`, run mode `morning-briefing`, commit, send the DM.
7. **The session reads and writes the vault.** It reads the assembled brain
   file, the knowledge base, `inbox.md`, meetings and the `.scout-cache` files,
   then writes today's action items, KB updates, meeting prep and review-queue
   entries, and commits with the session type and time in the message.
8. **The session is the only container that talks to work tools.** It follows
   the Run Modes row for `MODE` and uses whatever MCP connectors Claude Code
   exposes plus the `gh` CLI; every candidate action item is cross-checked
   against a second source before it is written. The Slack DM goes last.
9. **Telemetry lands after the session exits.** The Stop hooks walk the
   transcript once: token usage and cost to `session-tokens.jsonl`, one row per
   tool call to `connector-calls-YYYY-MM-DD.jsonl`. The tool-call log requires
   `SCOUT_MODE` in the environment; the runners export `SCOUT_FORCE_MODE`, and
   closing that gap is tracked as issue #121.
10. **Post-session bookkeeping is deterministic.** `backfill-prefixes` gives
    every new action item a stable `[#XXXX]` prefix from
    `.scout-state/id-map.json` and commits it separately, so the companion apps
    can key on IDs. On a non-zero exit, `rate-limit-detect.sh` asks the engine
    whether the last attempt hit a Claude limit (`scoutctl run-failure limit`:
    only a line of Claude Code's own counts) and then appends a `rate_limit`
    row, with `resets_at` when that line names the reset. `run-outcome.sh` records how the run
    ended in `run-outcomes.jsonl` (with the failure class the engine
    gave the last attempt, kept where a run can't write; the same reset as
    `resets_at` for a `rate_limited` run; and which brain file the session was
    given: its SHA-256, its size and the plugin version) and
    sends a Telegram notice at the first and second consecutive failure. The
    runner calls `scoutctl connector-health-report`, so `connector-health.md`
    refreshes even after a run that died before its phases. The runner then
    appends its own `usage-tracker.jsonl` row (`source=runner`, exit code),
    which is what the next tick and the heartbeat read. Last, `scoutctl brain-reads
    record` reads the session's transcript for which sections of its brain file
    it opened, and appends counts and shipped section names to
    `brain-reads.jsonl` under the run's id. Lines a shell command returned
    (`sed -n`, `head`, `grep -n`) count when its recorded output shows them. A
    file the run also read in a way that can't be placed keeps only a lower
    bound (`lines_read_at_least`). It stops reading after 10
    seconds, writes `unknown` when it can't tell, and the runner ignores its exit
    code. `scoutctl brain-reads summary` shows the last runs by mode.

## The weekly vault maintenance

One thing the tick starts is not a run. Scout commits to the vault many times a
day, and a killed git process can leave behind a lock that switches git's own
packing off for good (#923). So about once a week the tick starts
`scoutctl vault maintenance --scheduled`: `git gc --auto`, `git worktree prune`,
and the removal of temp objects and of a maintenance lock more than a day old.
It is a git job in its own process. It launches no Claude Code session and
spends no tokens, which is why it is a step of the tick and not a slot in
`schedule.yaml`: a slot exists to launch a session, and takes the session lock,
the budget gate and the network probe with it.

- **When.** Only on a tick with no slot to fire, with no slot's time within
  the longest one maintenance run can take, and with no run holding the
  vault's session lock. That longest run is added up from the timeouts of its
  git calls (`LONGEST_RUN_S` in `scout/vault_maintenance.py`, about 37
  minutes), so a run that started has finished or been stopped when the slot
  fires. The timeouts do not count time the Mac sleeps, so after a sleep a
  slot can still fire beside a pack, which is safe (see "Beside a run"). Each
  of those conditions means "ask again on the next tick" and is not recorded
  as anything. A week (`vault_maintenance.interval_days` in
  `scout-config.yaml`) must have passed since the last good run;
  `vault_maintenance.enabled: false` switches it off, and so does an
  `enabled` that is neither `true` nor `false` (a mistyped off switch such as
  `"false"` or `0`), which `scoutctl bootstrap doctor` names. A new install
  is due on its first quiet tick.
- **Never in the tick's way.** The tick stamps the start in
  `.scout-logs/vault-maintenance.json`, spawns the command detached and moves
  on. The first pack of a store nothing ever packed can take minutes and is
  stopped after 30, which is why it is never awaited under the tick lock.
  No second one starts within an hour of a start, and the command holds its
  own lock (`.scout-logs/vault-maintenance.lock`, dropped by the system with
  the process), so two never run at once even when a Mac slept through one.
- **Beside a run.** The command refuses while a run holds the session lock,
  and the scheduled one records that as put off, not failed, and is tried
  again within hours. It does not take the session lock itself: git's packing
  is safe beside commits, so a run that starts mid-pack is only slower.
- **When it fails.** A failed step, a pack stopped at its timeout, or a
  process that never reported back counts as a failure. "Never reported back"
  is judged an hour after the start, and only when nothing holds the
  command's own lock: a pack that is still running then (the Mac slept
  through part of it) is left alone, and neither restarted nor called a
  failure. It is retried a day
  later, then after two days, then four, and never further apart than the
  interval. `scoutctl bootstrap doctor` shows the reason until a good run
  clears it, the output of every scheduled run is appended to
  `.scout-logs/vault-maintenance.log`, and the tick's event log carries
  `vault_maintenance.started` (or `spawn_failed`).

`scoutctl vault maintenance` run by hand is separate: it reads and writes none
of this state.

## The opportunistic path

The heartbeat (`com.scout.heartbeat`, every 30 minutes) is the second way a run
starts. `scoutctl heartbeat run` launches `run-research.sh` or `run-dreaming.sh`
only when all gates pass: no `claude` process named `scout-` is running, `budget
check` returns 0, at least 120 minutes since the last tracker row (240 in the
off-peak window), and there is a work signal, meaning 4 hours since the last
dreaming row or uncommitted changes in the vault. Research wins when the last
research run is over 24 hours old and `knowledge-base/research-queue/` has an
item with `status: open` or `in-progress`. The heartbeat does not set
`SCOUT_FORCE_MODE`, so these runs record as `dreaming-manual` or
`research-manual`.
