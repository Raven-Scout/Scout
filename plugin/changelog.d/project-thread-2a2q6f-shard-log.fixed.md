- **`scripts/kb-shard-log.py` no longer empties a log when it is stopped, or the disk fills up, while it writes.** Each
  file is replaced in one step, and a split that was stopped partway carries on without writing entries twice.
