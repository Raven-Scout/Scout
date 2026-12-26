- **One odd note no longer empties the lists a run starts with** (`engine/scout/kb/ontology.py`,
  `engine/scout/scripts/session_context_kb.py`, `engine/scout/hooks/kb_pre_filter.py`). A list as a note's `name`,
  `relationships` written as plain words, a date as a key in the frontmatter, or a file name that isn't UTF-8 made the
  whole entity graph, `session-context.json` or `kb-filter.md` fail. Now everything else is still there, a note
  whose name isn't text is reported like one with broken frontmatter, and `scoutctl kb validate` names a note whose
  `relationships`, or some of them, aren't written as a type and a target.
