- **A trial write sandbox for scheduled runs on Linux, off by default** (`engine/scout/sandbox/linux_view.py`,
  `scoutctl sandbox linux-view on`). With bubblewrap installed, a run gets its own view of the disk: the vault is
  read-only but for its note folders, logs and a few files it edits in place, the home folder is almost empty, and
  commits go through the run's broker. The view is built from the same rules as the macOS sandbox, and a rule it would
  break stops the run. A `.claude/`, `.mcp.json` or repository a run leaves in a note folder is moved to a quarantine
  folder after the run, and health turns red. That includes a repository you make there yourself while a run is going, or
  after a run was killed and before the next one starts. `scoutctl sandbox status` says whether it works on this machine. Nothing
  changes for a run until the owner turns it on, and nothing changes on macOS.
- **`scoutctl sandbox replay --platform linux`** counts which calls of past scheduled runs the Linux view would refuse
  and macOS wouldn't. Counts and kinds of place only, never a path.
