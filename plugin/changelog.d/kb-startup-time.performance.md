- **`scoutctl kb` commands start about a quarter faster** (`engine/scout/cli.py`, `scout/kb/note_index.py`,
  `scout/sandbox/kb_broker.py`). On a small vault `kb query` went from about 245 ms to 175 ms. `scoutctl` builds only
  the command group it was called with, a lookup outside a scheduled run no longer loads the run broker, the check
  that the engine's code hasn't changed takes 2 ms instead of 17, and a stored graph keeps its parsed schema. A test
  limits which modules a `kb` read may load. Labels, denials and the audit log are unchanged.
