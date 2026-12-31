- **A run on a local model with a name like `qwen3:8b` shows its model.** The run history and the usage rows left out
  a name with a colon or an underscore, though the run itself used it (`templates/scripts/run-outcome.sh.tmpl`,
  `templates/scripts/write-session-cost.sh.tmpl`, `engine/scout/scripts/run_cost.py`, `engine/scout/health.py`).
