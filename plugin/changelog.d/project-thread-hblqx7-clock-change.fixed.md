- **A schedule in the hour the clocks change fires once** (`engine/scout/schedule.py`). When the clocks went back,
  a schedule between 01:00 and 02:00 ran in both passes of that hour. When they went forward, one in the missing
  hour ran again each time its cooldown ended, until the clock had moved a further hour on. The first pass now
  counts, and a time that never comes runs one hour later (02:30 at 03:30). None of the shipped schedules is in
  those hours.
