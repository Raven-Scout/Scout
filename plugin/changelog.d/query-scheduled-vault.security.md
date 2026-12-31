- **A scheduled run's `scoutctl query` reads only its own vault** (`engine/scout/cli.py`). The vault decides the
  privacy policy and where the audit line goes. A run, or an agent pinned with `SCOUT_READER`, could choose it with
  `--repo`, and at a folder above the vault a note that is private by its path was shown as an ordinary one. It now
  reads the configured vault (`SCOUT_DATA_DIR`, else the installed one). A `--repo` that names another folder is
  refused (exit 3, `vault_refused`), and the refusal's audit line goes to the real vault. The owner's own sessions
  are unchanged.
