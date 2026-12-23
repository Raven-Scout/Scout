- **One place decides why a run failed and whether to retry it** (`engine/scout/run_failure.py`, #937). The retry
  wrapper, the run ledger and the Claude Code adapter each kept their own patterns and could disagree; they now all ask
  `scoutctl run-failure`. It judges Claude Code's own output and exit code and leaves the session's answer out, so a
  briefing that quotes an error doesn't cause a retry or a sign-in alert.
  - A run is no longer retried when that can't help: a rejected login or a usage limit in the same attempt as a dropped
    connection ends the run at once, and so does a reached budget cap.
  - A sign-in race is refreshed once outside the sandbox before the retry, as before. If Claude rejects the login there,
    the run now stops, says to sign in again and is recorded as `oauth_expired`, instead of starting a second session.
  - `ETIMEDOUT` and `socket hang up` errors are now retried. A 500, a host that went to sleep and an unreachable API are
    recorded as `network` instead of `unknown`.
  - When the engine doesn't answer, it is asked once more after the usual wait. If it still doesn't, the run isn't
    retried (before, the wrapper retried on its own patterns) and is recorded as the new class `engine_unreachable`,
    which run health explains; before, the script named it from its own patterns. A rejected login still raises its
    alert. An engine that hangs is stopped after 60 s (`SCOUT_RUN_FAILURE_TIMEOUT_S`).
  - A run waits for another run's refresh of the Claude login instead of refreshing at the same time. A 403 during that
    refresh no longer counts as a rejected login; a 401 and Claude's own sign-in messages do.
