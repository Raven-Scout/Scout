- **A run reads the same amount of text however many years of notes there are.** Before, three things a run
  reads grew for ever; in an invented five-year vault they went from about 760 KB to 81 KB.
  - `.scout-cache/kb-filter.md` listed every file, and a run's Read cut it after the first folders of the
    alphabet. It now names at most 150 stale, 100 undated and 50 fresh files, front pages first, then the
    shortest freshness budget, then the longest overdue, with a line that counts the rest per folder. Dated
    source notes (`knowledge-base/sources/<month>/`) are written once, so they are counted and no longer listed
    as stale (`engine/scout/hooks/kb_pre_filter.py`).
  - `personal_tasks` in `.scout-cache/session-context.json` holds only unfinished tasks. It held every task ever
    finished too (`engine/scout/scripts/pre_session_data.py`).
  - Runs look a context note up by its tag instead of listing all of them (`phases/core/`).
- **`scoutctl health` no longer slows down with the square of the number of runs** (`engine/scout/health.py`). It
  runs after every run, in `doctor` and in the app. With five years of runs it takes about half the time, and
  its output is the same.
