- **The health check says when the Scout folder keeps no history** (`engine/scout/scripts/bootstrap_doctor.py`). Setup
  goes on when git is missing, and the folder it makes is then no git repository, so runs can't save their changes. The
  check used to pass it as healthy. It is a warning, not an error, so it never holds a self-update; its fix is to install
  git and run `/scout-update` or `scoutctl bootstrap upgrade`, which starts the history.
