- **A run you started on a local model stays on it when it has to wait in the queue** (`engine/scout/run_queue.py`). A
  run started with `SCOUT_AGENT_RUNTIME` or `SCOUT_MODEL` set, and queued because another run held the vault, was
  started again without them. So a run meant for a model on your own machine ran on Claude Code instead, which sent
  your notes to Anthropic and was billed. Both settings are now kept with the queued run.
