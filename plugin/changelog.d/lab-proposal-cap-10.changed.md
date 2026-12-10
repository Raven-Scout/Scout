- **The Lab now holds up to 10 proposed threads awaiting you, not 5** (`lab.max_open_proposals`, default 10).
  Research runs keep proposing until ten wait for your answer, and the heartbeat's "Scout may propose another"
  check uses the same figure. A vault that sets `lab.max_open_proposals` keeps its own value.
