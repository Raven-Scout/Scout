- **A Claude usage limit that pauses every run now tells you so** (`engine/scout/health_notify.py`). When a
  run's limit message named its reset, the pause was in the health report from its first sweep, but the
  notifier pushed only red findings and the one red-to-paused change, so a pause that started paused sent
  nothing on any channel and runs could stop for a day and a half unannounced. The first sweep of a pause now
  pushes once, saying until when; it is tried again if no channel delivered it, and a later pause pushes
  again.
