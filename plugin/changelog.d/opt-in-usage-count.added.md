- **An optional weekly usage count, off unless you turn it on** (`engine/scout/telemetry.py`). Once a week it tells the
  project that this copy of Scout is in use: a random ID made for the purpose, and the version. Nothing else is sent.
  - `scoutctl telemetry status` prints the exact message without sending it; `on` and `off` switch it, and `off` deletes
    the ID. `DO_NOT_TRACK=1` stops it, also when only your shell's startup files set it.
  - A fresh `scoutctl setup` asks once at a terminal, and the default is no. The answer is remembered, a no too, so the
    Mac app doesn't ask again. Upgrades and `--yes` never turn it on, and a scheduled run can't.
  - `scoutctl telemetry status --json` reports the choice, for the Mac app.
  - `PRIVACY.md`, its web page and the READMEs say what is sent, where and for how long. They also now give the Mac
    app's real update check, about once an hour.
