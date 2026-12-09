- **The graph verbs accept a slug, a path, a wikilink target, an alias or part of a name** (#968,
  `engine/scout/kb/name_resolution.py`). `kb neighbors`, `kb paths`, `kb related`, `kb entity`,
  `kb traverse` and `kb path` resolve their name arguments through the backend's new `resolve_entity()`,
  the same on the files and RelateDB backends. They try, in order: the exact name; what a note's
  `[[...]]` link of that text points to (a file stem or path before an alias, as the graph's own edges
  resolve); a name or alias in any case and without accents; a vault path (with or without
  `knowledge-base/` and `.md`, also through a symlinked folder; a project folder names its front page);
  a `[[wikilink]]` target or note stem; and whole words of one entity's name. A trailing `#heading` is
  ignored. When the input wasn't the exact name, the verb prints one line first, such as
  `resolved "jane" → Jane Doe` (to stderr under `--json`). Input that fits more than one entity fails
  with exit 2 and names the candidates. Input that fits none lists the closest names the reader can see,
  then the verb's usual "not found" line. An exact name, and a relationship target no note defines,
  work as before.
