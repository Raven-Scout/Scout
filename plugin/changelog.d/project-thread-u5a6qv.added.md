- **`scoutctl try` works from Scout.app's setup** (`engine/scout/first_run/look.py`). `--dry-run --json` now also prints
  a `look`, and the hidden `--look FILE` uses it instead of reading the computer again, so what Claude gets after a yes
  is exactly what was shown. `--claude-bin` names the `claude` to ask when it isn't on `PATH`.
