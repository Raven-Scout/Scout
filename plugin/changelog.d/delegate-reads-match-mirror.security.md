- **A delegate's live reads serve exactly what its mirror would hold** (`engine/scout/delegate_view.py`).
  `scoutctl mcp serve`'s `get`, `search`, `related`, `links`, `list`, `info` and `changes`, `scoutctl query`,
  and `scoutctl kb read | search | files | stat` read as a `delegate:<id>` used to read the working tree: text
  the owner hadn't committed, and lines naming a note hidden from that delegate, which its mirror leaves out.
  They now run over the delegate's view: the same plan of `HEAD` its mirror sync builds, kept under the
  vault's git directory and rebuilt when `HEAD`, the config, the owner's trust grants or the shared-reads
  ledger change. A delegate the committed `scout-config.yaml` doesn't list yet is refused (exit 3,
  `view_unavailable`), as its mirror is. `changes` shows a delegate only the notes in its view, every commit
  subject as `edited` and no author. Owner, autonomous and `elsewhere` readers, and the owner's own trusted
  `profile: owner` agent, read the vault as before.
- **No delegate is served a note's `subject:` frontmatter key** (`engine/scout/delegate_mirror.py`,
  `redact_lines`): the mirror and every live read drop it with the lines under it, and a note that sets it in
  a form a line can't remove (a flow mapping) is left out.
