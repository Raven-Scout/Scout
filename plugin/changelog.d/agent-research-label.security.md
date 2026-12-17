- **A scheduled run doesn't see a note an agent filed until you accept it.** A note under
  `knowledge-base/from-agents/` with no acceptance recorded in it (`accepted_at`, or a promotion) is untrusted text,
  so a run is shown neither its text, its title nor a link to it:
  - **In Scout's commands** (`engine/scout/kb/unaccepted.py`): `scoutctl kb` (`search`, `files`, `read`, `delta`,
    `backlinks`, `export`, `lint` and the rest), `repo preview` and the pre-session data leave it out for a run. You
    still see it everywhere, and once it is accepted runs do too. Observations you accepted with
    `scoutctl inbox review` read as before; a file you put in that folder by hand stays hidden from runs unless its
    frontmatter has an `accepted_at` date.
  - **When a run opens files itself** (`engine/scout/hooks/kb_read_gate.py`): Read is refused for such a note under
    any name for it, and so is a shell command that copies one or hands it to a script. A run can't read your own note
    graph snapshot (`.scout-cache/relate/full-*`) in such a vault either, since it holds every note's text.
  - **In git** (`engine/scout/kb/agent_git.py`): before `scoutctl repo sync` brings in a commit that touches
    `knowledge-base/from-agents/agnes/`, it adds one line to the vault's `.git/info/attributes`, and git then says
    "Binary files differ" for that folder instead of printing the notes. That holds for your own `git diff` and
    `git show` too; add `--text` to see them.
