- **Catching up after missed schedules no longer runs nothing** (`engine/scout/scripts/schedule_tick.py`). When two
  "collapse" schedules of one kind were both late, Scout kept only the later one. If that one's missed window was
  shorter and had already closed, both were skipped, though the earlier one could still run. It now keeps the latest
  one that can still run. The shipped schedules' windows can't reach this; edited ones can.
