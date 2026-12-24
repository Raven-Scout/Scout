- **Antigravity runs need agy 1.6.2 or later, and ask before every tool call that isn't a read**
  (`engine/scout/agent_runtimes/antigravity.py`, `check.py`). agy ignores a safety hook that fails, and its default
  Auto mode edits files without asking. A run's settings now turn Auto mode off and set strict tool permission, and
  an older agy is refused (`version_unverified`; `scoutctl bootstrap doctor` says so too). Every Antigravity run is
  still refused until Scout's checks are proven to hold in it.
