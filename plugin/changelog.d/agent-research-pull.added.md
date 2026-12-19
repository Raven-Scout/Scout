- **Research an Agnes agent saves for you comes home on its own, and nothing goes up** (`engine/scout/repo_research.py`,
  `scoutctl repo pull-research`). An agent you ask for research in Agnes saves it as one new note under
  `knowledge-base/from-agents/agnes/` in your hosted copy. Once you turn pulling on, the schedule tick brings such
  notes home every 15 minutes, between runs and never in the 5 minutes before one, without a full sync:
  - **It's off until you turn it on:** `scoutctl repo pull-research --enable`, at the keyboard (a run is refused). It
    needs the link and `knowledge-base/from-agents/agnes/**` in `privacy.sync_only`; if the list leaves the folder
    out, it names the `scoutctl repo sync-only` step to take and widens nothing itself. `--disable` turns it off, and
    `scoutctl repo pull-research` on its own pulls once.
  - **It only pulls.** It never pushes, so the next `scoutctl repo sync` uploads your own work as before, on top of
    the notes.
  - **It takes research notes and nothing else.** It stops at the first commit in Agnes that isn't a new, unaccepted
    research note in a commit of its own, and leaves that commit and the rest for a full sync. Notes arrive
    unaccepted, so scheduled runs can't read them until you accept them, and their commits name
    `Agnes <noreply@agnes.invalid>`, whatever the hosted copy's commit said.
  - **Git hides the notes first.** Nothing is fetched until the vault's `.git/info/attributes` has the line that
    keeps git from printing the notes to a run. The tick also adds that line whenever the vault's history holds
    such a note, pulling on or off, so a fresh clone gets it too.
  - **One writer at a time.** The pull commits under the Repository Writer Lease and the vault's session lock, and
    waits for the next tick when a run or Agnes holds either, when HEAD is detached or mid-merge, rebase,
    cherry-pick or revert, and while an earlier pull is still going. One pull brings home at most 50 notes. A `scoutctl repo sync` started during those few seconds
    is refused with `repository_lease_held`; run it again a moment later.
  - **`scoutctl health` and the doctor say when it needs you:** at once when a pull stopped (with the fix: usually
    `scoutctl repo sync`), after a day without reaching Agnes (pulls that only waited included), and when git would print the notes. There is no
    separate notification.
