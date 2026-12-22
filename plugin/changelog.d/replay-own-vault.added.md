- **`scoutctl replay` plays your own vault's latest run back in about 20 seconds** (`engine/scout/replay/own.py`):
  what it read, the claims it wrote, its review-queue entries, how the daily list changed, and its commits.
  `--run ID` picks another run, `--svg PATH` writes an animated SVG, and `scoutctl replay record -o FILE` keeps the
  run as a file to play later. Both files are readable only by you, and neither can be written inside the vault.
  - **Its text stays in your terminal.** There the replay shows claim lines, note names, item titles and commit
    subjects, after a warning. A saved replay (`record`, `--svg`, or output into a file or a pipe) holds none of that:
    only counts, the run's kind and times, connector names, kinds of step, markers and commit SHAs. A slot you named
    yourself shows as "custom". No switch puts the text back.
  - **Which run.** The latest run that finished and made a commit. A run that was skipped or only waited for another
    is never picked by itself, and a run counts from when it got the vault, so another run's work is never shown as
    its own.
  - **Whose commits.** The run-commit ledger names the run's commits, and each one is compared with its own parent, so
    your own commits and merged older work aren't shown as the run's. Without an exact record, or while another run
    of that kind was at work, the commit's subject decides, and the replay says on screen that this is a guess and
    how many commits it covers. An edit of yours that was still uncommitted when the run
    committed the same file can't be told apart from the run's work.
  - **What is left out** (`engine/scout/replay/privacy.py`). A note, list item or queue entry is shown only if your
    privacy settings let it leave the vault, both as the run committed it and as it is now. That leaves out everything
    under `personal/`, notes marked private or local-only, notes shared with you, and notes that have moved or gone
    since. It also leaves out Personal sections of the daily list, and lines that link to or name a private note or
    hold something that looks like a credential. A commit that touches any such file shows as "vault update". When
    anything is left out, the last line says "some left out". Damaged
    privacy settings stop the replay.
  - **What it read** comes from every session of the run and their subagents. When a session is no longer on this
    machine, the replay says that the reads are unknown, or "at least" how many there were. A `gh` command counts as
    sent only when its line's exit status is its own; any other reads "may not have run or may have failed".
