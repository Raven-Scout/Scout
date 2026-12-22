- **One place decides why a run failed and whether to retry it** (`engine/scout/run_failure.py`, #937). The retry
  wrapper, the run ledger and the Claude Code adapter each kept their own patterns and could disagree; they now all ask
  `scoutctl run-failure`. It judges Claude Code's own output and exit code, never the session's answer, so a briefing that
  quotes an error can't cause a retry or a sign-in alert.
  - A run is no longer retried when that can't help: a rejected login or a usage limit in the same attempt as a dropped
    connection ends the run at once.
  - A sign-in race is refreshed once outside the sandbox before the retry, as before. If Claude rejects the login there,
    the run now stops, says to sign in again and is recorded as `oauth_expired`, instead of starting a second session.
  - `ETIMEDOUT` and `socket hang up` errors are now retried. A 500, a host that went to sleep and an unreachable API are
    recorded as `network` instead of `unknown`.
  - Without an engine that can answer, a failed run isn't retried; a rejected login still raises its alert.
  - Two runs never refresh the Claude login at the same time.
