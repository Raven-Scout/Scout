- **The knowledge graph never follows a symlink out of the vault** (`engine/scout/kb/ontology.py`,
  `engine/scout/kb/file_walk.py`). `KnowledgeGraph.load` walked the KB with `Path.rglob`, so a
  symlinked note, or a note in a symlinked folder, became an entity for every reader (`elsewhere`
  included), even when the link pointed outside the vault or at a plumbing file no reader lists, and
  `kb query`/`kb stats` counted one more entity than `kb files` listed. The graph now takes its notes
  from the engine's file index walk, the one `kb files` and the privacy index use: no symlink is
  followed, `.git` and other plumbing are left out, and notes are walked sorted by path rather than
  in the disk's order. Found by the RelateDB Phase 1a privacy review.
- **`kb structure` walks project folders the same way** (`engine/scout/kb/structure.py`). A trim
  never moves detail into a symlinked note (the move would land in the link's target), a linked
  project folder or front page is not a project, and a rebuild never runs over a folder holding a
  linked note or folder (it could read or write the target, which no label covers): a shared page
  falls back to a trim, and an unshared one is held back as `share_blocked`.
