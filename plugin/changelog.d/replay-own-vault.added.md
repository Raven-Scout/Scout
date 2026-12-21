- **`scoutctl replay` plays your own vault's latest run back in about 20 seconds** (`engine/scout/replay/own.py`):
  what it read, the claims it wrote, its review-queue entries, how the daily list changed, and its commits.
  `--run ID` picks another run, `--svg PATH` writes an animated SVG, and `scoutctl replay record -o FILE` keeps the
  run as a file to play later. Both files are readable only by you, and neither can be written inside the vault.
  - **Whose commits.** The run-commit ledger names the run's commits, and each one is compared with its own parent, so
    your own commits and merged older work aren't shown as the run's. Without a record, the commit's subject decides,
    and the replay says on screen that this is a guess. An edit of yours that was still uncommitted when the run
    committed the same file can't be told apart from the run's work.
  - **What is left out** (`engine/scout/replay/privacy.py`). A note, list item or queue entry is shown only if your
    privacy settings let it leave the vault, both as the run committed it and as it is now. That leaves out everything
    under `personal/`, notes marked private or local-only, notes shared with you, and notes that have moved or gone
    since. It also leaves out Personal sections of the daily list, and lines that link to or name a private note or
    hold something that looks like a credential. A commit that touches any such file shows as "vault update". Privacy
    settings that can't be read stop the replay.
  - **Read it before you share it.** No check sees a paraphrase. What stays in is text from your vault: claim lines,
    note names, item titles and commit subjects, and with them any people, channel names and ids, repo names, issue
    keys and thread ids. The command says so whenever a replay of your vault is written to a file or piped.
  - **What it read** comes from every session of the run and their subagents. When a session is no longer on this
    machine, the replay says that the reads are unknown, or "at least" how many there were.
