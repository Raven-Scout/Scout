- **The weekly vault maintenance: four corrections from review** (#965).
  - A mistyped off switch now means off. `vault_maintenance.enabled` set to anything but `true` or `false`
    (`"false"` in quotes, `0`), or `vault_maintenance: false` written without the mapping, used to leave the
    weekly run on; it is now off until the value is fixed, and `scoutctl bootstrap doctor` goes on naming the
    setting and says so. A bad `interval_days` still falls back to 7 days.
  - `scoutctl bootstrap doctor` no longer calls a pack that is still running a failure. A pack on a Mac that
    slept part of the way can be going hours after it started; the doctor used to report it as "never started,
    or was stopped" from the second hour until it finished. It now asks whether a scheduled run holds the
    command's own lock, and only a start with no end and nothing running counts as failed.
  - It keeps further away from a slot: about 37 minutes before a slot's time, not 30. The 30 minutes were the
    pack's timeout alone; the new figure adds up every git call of a run and the time each gets when stopped.
    After a sleep a slot can still fire beside a pack, which is safe and only slower.
  - A path outside the vault is hidden from the report wherever it stands in git's message. It was only
    recognised after a space, a quote or a few other characters, so output of a `pre-auto-gc` hook such as
    `x >/some/where` or `x|~/some/where` was repeated as it came.
