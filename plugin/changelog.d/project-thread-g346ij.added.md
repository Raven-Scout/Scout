- **`scoutctl kb undo <save>…` takes back what a save did to your notes** (`engine/scout/kb/undo.py`). It undoes
  one save, several, or with `--note` one note's change, in one new commit, and keeps every edit made since to other
  lines. `--dry-run` shows what would change. If the same lines were edited again, a note has unsaved edits, or
  undoing would let more readers see a private note, nothing is written and it says which note and why. Only files
  under `knowledge-base/` are undone. Anything typed in a note while the run was going was saved with it and goes back
  too, so look at the lines first. A merge isn't undone, only the saves it brought in. Owner only, and not while a run
  is live.
