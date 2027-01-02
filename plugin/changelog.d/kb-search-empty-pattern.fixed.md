- **`scoutctl kb search` refuses an empty pattern** (`engine/scout/kb/read.py`). An empty pattern (or one of
  spaces only) matched every line in the vault; it now exits 2 with "the pattern is empty", as `kb search --ranked`
  already did.
