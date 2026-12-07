- **An agent can propose an edit to a note** (`engine/scout/delegate_proposals.py`, `engine/scout/delegate_review.py`).
  `scoutctl inbox propose note-edit --path knowledge-base/…/<name>.md --old <text> --new <text>` (repeatable, or
  `--edits-file`) proposes exact replacements in a note its mirror shows. `inbox apply` never applies one: it waits
  in `scoutctl inbox review`, shown as a diff, until you accept or reject it. Accepting it checks that each old
  text was in the delegate's mirror copy, is still in what it would see now, occurs exactly once below the
  frontmatter, and that the note's frontmatter and privacy label stay as they were; then it writes the edit in
  one commit. The replacement text can't add links, tags, comments or task checkboxes. `scoutctl inbox revert`
  puts the note back while it is unchanged since. The edited note keeps its own label, so whoever can read
  that note reads the change.
- `scoutctl query changes`, `query list` and `query links`, and the same three tools on `scoutctl mcp serve`: what changed since a time (a duration, a date, or a commit's full sha; only the owner may give other revisions), at most 2000 commits back, with "(subject withheld)" for a subject that names a note the agent can't see, a folder's notes and subfolders, and a note's wikilinks both ways, each within what the asking agent may see.
- `scoutctl mcp serve --inbox <agent>=<clone>` (or `SCOUT_MCP_INBOXES`): a delegate's agent gets `propose_note_edit`, `propose_observation` and `propose_task_update`, which push a proposal to its inbox for the owner to review. A note edit is checked against the note as the agent is shown it first. The push runs outside the server's lock; one that can't finish returns `pushed: false` and the proposal goes out with the next one. `deploy/mcp/mac-setup.sh` sets the clone up with `SCOUT_MCP_INBOX=<owner>/<repo>`.
