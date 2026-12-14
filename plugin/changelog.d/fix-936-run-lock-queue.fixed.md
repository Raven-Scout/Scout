- **A run that loses its wait for the session lock is queued, not dropped** (`engine/scout/run_queue.py`,
  `engine/scout/scripts/schedule_tick.py`, `templates/scripts/scout-lock.sh.tmpl`, the four runners,
  `templates/scripts/run-outcome.sh.tmpl`; #936). A run still waits up to 30 minutes for a busy lock. If the lock
  stays busy, the run now goes into `.scout-state/run-queue.json` and exits, and its ledger row says `queued`.
  The schedule tick starts it again, as the same run (mode, slot, trigger, a reply's Telegram event), on the first
  tick when no run is going or starting and the tick started no slot. That run's own row has the real outcome and
  `queued_since`. Event-triggered runs and runs started by hand are queued too: before, only scheduled slots were
  offered again (#919).
  - **Duplicates follow the redundant-run policy** (`SCOUT_REDUNDANT_WAIT`, #218). Under `enforce` (the default
    for dreaming and research), a second run of a scheduled kind that is already queued records
    `skipped_redundant`, and a queued run is dropped as `skipped_redundant` when a run of its kind finishes ok
    while it waits. Under `warn` or `off` (the default for briefings, consolidations and replies) every run is
    queued as itself (two runs of one mode that ask in the same second are two runs), as #218 runs them. A
    run's kind comes from its slot's type in the schedule or a one-off mode: a `manual` slot such as a weekly
    review, or an event trigger's skill, is never taken for a consolidation. At most 16 runs wait.
  - **Expiry.** A queued run expires two hours after it first asked for the lock. A scheduled run also expires
    when its slot's missed window closes, and a reply after 50 minutes, before the Telegram source sends its
    messages to a new reply run. An expired run records `skipped_lock` at its expiry, as a lost wait did
    before. A queued run whose slot or trigger was removed is dropped as `skipped_lock`.
  - **Run ids** (#941). The tick starts a queued run as it starts a slot: with a run id of its own, a `spawn`
    step, and the id on its `queue.fired` event. The queue keeps the id of the run that was queued, so an
    expired or superseded run's row carries the same id as its `queued` row, and the events name it as
    `queued_run_id`. The runner's call to `run-queue add` is a `queue` step in `run-events.jsonl`.
  - The tick starts one queued run per tick: replies first, then the schedule's order. A `queued` row with no
    queue entry behind it counts as `skipped_lock` for the slot's re-offer.
  - Run health's lock warning (`lock.skips`) counts `queued` rows as well as `skipped_lock`, one count per run: the
    rows of one lost run (queued, queued again, expired) all name when it first asked for the lock.
  - `scoutctl run-queue list` shows the queue, and `scoutctl schedule tick --explain` lists it.
  - The queue file and its lock are protected from runs and kept out of git (`templates/.gitignore.tmpl`).
    `run-queue add` refuses a caller that is part of the run holding the lock.
  - The app shows a `queued` row as a lock wait, not a failure (`apps/macos/Scout/Health/RunLedger.swift`). An
    app build from before this release shows it as a failed run until the app is updated; it reads the row
    without trouble otherwise.
- **One answer to "is a run live, and which?"** (`engine/scout/run_state.py`). Run health, the weekly git upkeep,
  the self-update, the Telegram source, the tick and `schedule run-once` ask `run_state()` instead of reading the
  session lock in their own ways, and `phases apply-local` takes the lock at the path `run_state` names.
  Behaviour is unchanged.
