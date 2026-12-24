- **`kb` graph commands say when a name isn't in the knowledge base** (`engine/scout/kb/read.py`,
  `scout/kb/name_resolution.py`). A mistyped name got "No neighbors found" or "No path", which reads as an entity with
  no connections. `kb neighbors`, `related`, `traverse`, `path`, `paths` and `via` now answer `no entity matches
  "<name>"` with the closest names or "check the spelling", and `kb backlinks` answers `no note at "<path>"`. A note
  the reader may not see gets exactly the same answer as one that doesn't exist. With `--json` the line goes to stderr
  and the JSON keeps its shape. The exit code is still 0.
