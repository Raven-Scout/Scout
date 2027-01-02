- **A run Claude refuses because of the account is recorded as `no_access`** (`engine/scout/run_failure.py`), not
  `unknown`: no paid plan, a company that doesn't allow Claude Code, or an account on hold. Run health says so and what to
  do, and the run isn't retried or resumed.
- **Setup's refusal of a folder with other files in it is easier to read** (`engine/scout/scripts/bootstrap_auto.py`).
