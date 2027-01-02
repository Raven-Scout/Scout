- **Scout remembers which note changes you undid** (`engine/scout/kb/undone.py`). `scoutctl kb undo` takes an optional
  `--reason "…"`, and every undo is recorded in its own commit. Before a run edits your notes it reads the undone
  changes (`undone_changes` in its session context, or `scoutctl kb undone`) and doesn't make one again until a source
  from after the undo supports it. Then it asks you in the review queue and leaves the note alone. Undoing the undo, or
  making the change yourself, ends that. A new eval scenario, `undone-change`, checks the rule.
