- **A sync from Agnes keeps this computer's own runner scripts, helpers and run config** (`engine/scout/repo_sync.py`).
  Replaying a mirror commit no longer overwrites the runner scripts, the installed helpers under `scripts/`, `hooks/`
  and the agent-config dirs, or `scout-config.yaml` and the connector-config files; this computer keeps its own copy
  (bootstrap regenerates them per machine) and reconciles the mirror on the next push. Ordinary notes still come home.
