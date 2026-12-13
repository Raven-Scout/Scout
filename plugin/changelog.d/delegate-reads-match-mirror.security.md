- **A delegate's live reads serve exactly what its mirror would hold** (`engine/scout/delegate_view.py`).
  `scoutctl mcp serve`'s `get`, `search`, `related`, `links`, `list`, `info` and `changes`, `scoutctl query`,
  and every `scoutctl kb` command read as a `delegate:<id>` (`read`, `search` with or without `--ranked`,
  `files`, `stat`, `classify`, `policy`, the graph commands) used to read the working tree: text the owner hadn't
  committed, and lines naming a note hidden from that delegate, which its mirror leaves out. They now run over
  the delegate's view: the same plan of `HEAD` its mirror sync builds, kept under the vault's git directory and
  rebuilt when `HEAD`, the config, the owner's trust grants, the shared-reads ledger or the engine change. The
  view's key and its plan read one snapshot of the config and the grants. A view that can't be built (the
  committed `scout-config.yaml` doesn't list the delegate yet, a folder that can't be written) refuses the read
  (exit 3, `view_unavailable`). `changes` shows a delegate only the notes in its view, every commit subject as
  `edited` and no author. `kb delta` lists a delegate only the paths in its view, with the same subject and no author, and refuses
  `--diff`. `kb policy` shows a delegate its view's policy, never the other delegates or the folders kept from it,
  and refuses a delegate reader that has no view.
  Owner, autonomous and `elsewhere` readers, and the owner's own trusted `profile: owner` agent, read the vault
  as before.
- **A delegate's agent is never read as `elsewhere` instead** (`engine/scout/kb/agent_query.py`): an agent the
  live `scout-config.yaml` doesn't list is refused (`view_unavailable`) rather than served the working tree as
  an `elsewhere` reader when any committed version of the config listed it (removing a delegate never widens
  what its token reads), when the live config or the one at `HEAD` is missing or can't be read, or when the MCP
  server holds the agent's inbox clone.
- **A delegate's proposed note edit is checked against the note as committed** (`propose_note_edit`): an
  uncommitted note is denied as a missing one is, and text on an uncommitted line no longer changes the answer.
- **No delegate is served a note's `subject:` frontmatter key** (`engine/scout/delegate_mirror.py`,
  `redact_lines`): the mirror and every live read drop it with the lines under it, and a note that sets it in
  a form a line can't remove (a flow mapping) is left out.
