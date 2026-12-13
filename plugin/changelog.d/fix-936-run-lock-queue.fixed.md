- **A run that loses its wait for the session lock is queued, not dropped** (`engine/scout/run_queue.py`,
  `engine/scout/scripts/schedule_tick.py`, `templates/scripts/scout-lock.sh.tmpl`, the four runners,
  `templates/scripts/run-outcome.sh.tmpl`; #936). A run still waits up to 30 minutes for a busy lock. If the lock
  stays busy, the run now goes into `.scout-state/run-queue.json` and exits, and its ledger row says `queued`.
  The schedule tick starts it again, as the same run (mode, slot, trigger, a reply's Telegram event), on the first
  tick when no run is going or starting and the tick started no slot. That run's own row has the real outcome and
  `queued_since`. Event-triggered runs and runs started by hand are queued too: before, only scheduled slots were
  offered again (#919).
  - **One entry per kind of run** (reply, briefing, consolidation, dreaming, research). A second run of a kind
    that is already queued records `skipped_redundant`; the queued run does its work.
  - **Expiry.** A queued run expires two hours after it first asked for the lock. A scheduled run also expires
    when its slot's missed window closes, and a reply after 50 minutes, before the Telegram source sends its
    messages to a new reply run. An expired run records `skipped_lock`, as a lost wait did before.
  - A queued run is dropped as `skipped_redundant` when a run of its kind finishes ok while it waits. The tick
    starts one queued run per tick: replies first, then the schedule's order.
  - `scoutctl run-queue list` shows the queue, and `scoutctl schedule tick --explain` lists it.
  - The queue file and its lock are protected from runs and kept out of git (`templates/.gitignore.tmpl`).
    `run-queue add` refuses a caller that is part of the run holding the lock.
  - The app shows a `queued` row as a lock wait, not a failure (`apps/macos/Scout/Health/RunLedger.swift`).
- **One answer to "is a run live, and which?"** (`engine/scout/run_state.py`). Run health, the weekly git upkeep,
  the self-update, the Telegram source, the tick and `schedule run-once` ask `run_state()` instead of reading the
  session lock in their own ways. Behaviour is unchanged.
