- **Setup notices when Claude Code isn't signed in** (`engine/scout/setup_wizard.py`). It offers to sign you in before
  it looks for your tools, and doesn't start a first briefing that can't run. Before, setup said all was well and that
  briefing failed within a second, without a word.
- **Setup on Linux says when cron isn't running** (`engine/scout/scripts/install_cron.py`), and how to start it. No
  scheduled run would ever have started.
- **`scoutctl health` says "Claude Code isn't signed in"** when no run has ever worked, instead of "your Claude login
  expired".
- **Setup and `scoutctl try` say "this computer"**, not "this Mac", which was wrong on Linux.
- **`scoutctl lab lint` finds nothing on a new vault**, where it failed because there is no lab folder yet.
