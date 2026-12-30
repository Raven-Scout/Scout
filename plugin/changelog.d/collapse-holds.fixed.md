- **A late wake runs one schedule of a kind, not each in turn** (`engine/scout/scripts/schedule_tick.py`). With
  `on_miss: collapse`, only the latest overdue schedule of a type should run. That held for one tick: five minutes
  after it started, the one dropped for it started as well, so a Mac opened at 22:05 ran both dreaming sessions. The
  drop now lasts. If the later schedule can't start, the earlier one still runs. Health doesn't call a schedule stale
  when it was dropped for one that ran, and still does when that one never ran.
