- **Eval sessions are kept apart** (`engine/tests/eval/harness/isolation.py`). A Track R or Track S session reads its own
  copy of the vault, which has one commit and sits away from the results and the question file, and Claude Code's read
  limits are set to match. After each session, scenarios included, a check marks the sample invalid if the session read
  anything else. Track R now stops at the account's usage limit, as Track S does, and both print a spending estimate
  with their plan.
