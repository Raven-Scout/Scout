- **The log of what runs read in the knowledge base no longer grows without limit.** `.scout-logs/kb-reads.jsonl`
  and `.scout-logs/kb-lint.jsonl` move to `kb-reads.1.jsonl` and `kb-lint.1.jsonl` at 8 MB, replacing the older
  copy, and the doctor's count of the last week reads both files. After some months of runs the doctor would have
  warned "nothing caps this log yet" on every check (`engine/scout/kb/read_log.py`, `engine/scout/kb/lint.py`).
