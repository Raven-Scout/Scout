- **A scheduled run's `scoutctl kb` reads only its own vault** (`engine/scout/cli.py`; the follow-up to
  #826's security review). The folder a `kb` command takes as the vault decides the privacy policy, the protected
  folders and where the audit line goes. A run could choose it with `--repo` (the vault's parent, or a folder outside it), with `--kb-root`, or
  with the folder it ran in. A note that is private by its path was then labelled as an ordinary one, also for
  a `--reader` the run narrowed to (`elsewhere`, a delegate, another person's agent), and the audit line was
  written outside the vault. #826 fixed this for `kb edit` only.
  - Every `kb` command that resolves a reader (`read`, `files`, `search`, `stat`, `delta`, `classify`,
    `policy`, `shares`, `check-outbound`, `check-query`, `structure`, `edit` and the graph commands) now takes
    a scheduled reader's vault from `SCOUT_DATA_DIR` only, and it must hold `scout-config.yaml`. A `--repo`
    that names another folder, or a `--kb-root` outside the vault, is refused (exit 3), and the refusal's
    audit line goes to the real vault. A `--repo` that names the same vault still works. The owner's own
    sessions are unchanged.
