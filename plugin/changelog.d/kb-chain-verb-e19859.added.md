- **`scoutctl kb via` answers set questions from typed relationship chains** (`engine/scout/kb/chain.py`,
  #970). It follows a chain of relationship types from a start entity and returns every entity at the
  end, each with its hop count, the nodes that connect it and up to five paths: `kb via "<project>"
  any:person any:project --status open --exclude-hubs` lists the other open projects that share a person
  with it, `--and "<other>" any:person` intersects two chains (people on both), and
  `dependency_of,blocks+ --max-depth 4` is the blast radius of a slip. A step is
  `REL[,REL...][+][:TYPE]`, with `any` for every type and the inverse types the graph materialises.
  `--exclude-hubs[=N]` neither passes through nor returns a non-project entity linked to more than N
  open projects (default a quarter of them, at least 4) and lists what it left out; `--status` (`open`
  for anything not done) and `--type` filter the end set. `--limit N` (default 50, `0` for all) caps the
  members, fewest hops first, and the output says when it cut; each member names up to 20 connecting
  nodes and counts the rest. Start names resolve like every graph verb's (#968). Both
  backends implement it (`FilesBackend` over `KnowledgeGraph.relationships`, `RelateBackend` with one
  Cypher match per hop over `r.ontology_type`), see only what the reader sees, and agree on every case
  in the tests.
