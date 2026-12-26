- **A Claude usage limit that pauses every run now tells you so** (`engine/scout/health_notify.py`). When a
  run's limit message named its reset, the pause was in the health report from its first sweep, but the
  notifier pushed only red findings and the one red-to-paused change, so a pause that started paused sent
  nothing on any channel and runs could stop for a day and a half unannounced. The first sweep of a pause now
  pushes once, saying until when. It is tried again if no channel delivered it. A later pause pushes again, and
  so does one whose end moves half an hour or more later, such as a weekly limit hit right after a 5-hour one
  lifted.
