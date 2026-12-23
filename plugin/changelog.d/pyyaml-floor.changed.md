- **A note whose header uses YAML merge keys is now private, because YAML versions resolve them differently**
  (`engine/scout/kb/privacy.py`, `engine/scout/yaml_safe.py`). A merge key (`<<:`, or a key tagged `!!merge`) at any
  depth makes the header count as unparseable, so the note is private and unshared, and the commit check and the
  graph say why. Write the merged keys out to have the note's own settings read again. A quoted `"<<"` key, anchors
  and aliases read as before. The classifier version goes to 9, so cached labels rebuild, and
  `privacy-corpus.json` gains cases for each shape.
- **A YAML merge key at the top level of `scout-config.yaml` or in its `privacy:` block is refused**
  (`engine/scout/kb/{privacy,lint_privacy,share}.py`, `engine/scout/repo_sync.py`,
  `engine/scout/agent_runtimes/consent.py`), as a file that can't be read is: sync, sharing and a scheduled run's
  commit stop until the settings are written out in full, and the message, the doctor and run health name the
  line. Merge keys in other sections still work.
- **The engine requires PyYAML 6.0.5** (`engine/pyproject.toml`).
