- **A sync to Agnes asks about trading-looking files in every commit it sends** (`engine/scout/repo_sync.py`), not only
  those on disk. `scoutctl repo link` and `scoutctl repo sync` name the path and wait for `--confirm-sync` or a
  Local-Only Path, as before. An agent's mirror checks the files it sends the same way
  (`engine/scout/delegate_mirror.py`).
