- **A schedule that can't start no longer holds up the others, and Health says so**
  (`engine/scout/scripts/schedule_tick.py`, `engine/scout/health.py`). When the first schedule due couldn't start,
  because its runner script was missing or not executable or it was set to `runtime: remote`, Scout tried only that
  one every five minutes until its window closed. Every other schedule waited, some past their own window, and Health
  stayed green. The next schedule due now starts instead, and a red `slot.start_failed:<schedule>` finding names the
  one that can't and why.
