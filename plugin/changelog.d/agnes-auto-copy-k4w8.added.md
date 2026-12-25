- **The copy of your notes on Agnes stays fresh on its own** (`engine/scout/repo_autocopy.py`). Turn it on once with
  `scoutctl repo auto-copy --enable`, or link with `scoutctl repo link --auto-copy`. The schedule tick then sends what
  `scoutctl repo sync` would, every 15 minutes while the computer is awake and never beside a run. It only sends: when
  Agnes holds a change of its own it stops and says to run `scoutctl repo sync`. It also tells Agnes how old the copy
  is, so an Agnes that supports it says so with each answer. `--status` and `scoutctl health` say when copying stopped
  and what to do.
- **`scoutctl repo renew-token` replaces an expired Agnes token** and keeps the link and the copy. Before, only
  unlinking and linking again did.
