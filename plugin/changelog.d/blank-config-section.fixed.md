- **A blank section in `scout-config.yaml` no longer breaks updates** (`engine/scout/scripts/bootstrap.py`,
  `engine/scout/scripts/bootstrap_doctor.py`). With `user:`, `connectors:` or `plugin:` left with nothing under it, an
  update rewrote its files, then crashed before recording the new version. It now finishes. The doctor also no longer
  crashes when `plugin` isn't a mapping.
