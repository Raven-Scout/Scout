- **A schedule set to Skip now skips a run the Mac was asleep or off for** (`engine/scout/scripts/schedule_tick.py`).
  This changes what Skip (`on_miss: skip`) does. Until now it ran a missed run late, inside the catch-up window,
  exactly like Run late. Now, when the Mac was asleep or off at the schedule's time, that run is dropped for the
  day and the schedule waits for its next time. Vaults set up before Skip was retired from the default schedule
  still have it on their dreaming schedules (and sometimes research): on those, a dreaming run the Mac sleeps
  through no longer runs hours late the same evening or night. Set a schedule to Run late to keep the old behaviour.
  - How the tick tells: every tick writes the time it ran to `.scout-state/schedule-tick-seen.json`, the ticks that
    find the tick lock held included. Ticks are five minutes apart while the Mac is awake, so more than 15 minutes
    between two of them is time the Mac was asleep or off (or the schedule-tick job was not loaded). A Skip schedule
    whose time fell in that gap is dropped, unless the tick reaches it within 15 minutes of its time.
  - A run that is late only because Scout was busy still runs: an afternoon run that overran, a run waiting for the
    session lock, a higher-priority schedule that went first, a usage-limit pause. The tick keeps running through
    all of these, so there is no gap.
  - Nothing is dropped on the first tick after an install or upgrade (no earlier time recorded), on a change of
    time zone (the times are UTC), or when the clock is set back.
  - A dropped run is recorded once, as a `slot.skipped` event with reason `mac-asleep` and the gap it fell in, and
    in `.scout-state/schedule-asleep-skips.json` so it does not run late on a later tick. `scoutctl health` lists it
    as a note (`slot.asleep_skipped:<slot>`, for a day), not a warning, and a Skip schedule that goes stale this
    way says its runs were skipped because the Mac was asleep.
  - Run late (`fire`) and Latest only (`collapse`) are unchanged.
