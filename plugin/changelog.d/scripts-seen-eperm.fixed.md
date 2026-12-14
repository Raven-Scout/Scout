- **kb-read-gate records a run's script once per run again, and no longer fills `engine-errors.jsonl`**
  (`engine/scout/hooks/kb_read_gate.py`). The hook runs inside a scheduled run's OS sandbox, which
  denies it the owner's store it kept that record in (`~/.local/state/scout/scout-kb-read-gate-scripts.json`
  is a protected root). Every write failed with EPERM, was logged as `hook:kb-read-gate:scripts-seen` (which
  `bootstrap doctor` then reported), and the script was recorded on every call. The gate now works out what a
  run has had recorded from its own `kb_read_gate.unresolved_read` rows, which carry a hash of the run's id
  and of each script, never a name, and counts only the gate's own rows. A run can append to, truncate or
  back-date that log (it was never protected from runs), but editing it lets a run do no more than it already
  could: a row it forges to skip a script's record still records that script in that run, and a row it removes
  gets the script recorded again. The old store is no longer written but
  stays protected, since an older engine still reads it.
