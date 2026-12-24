- **A privacy rule that keeps a file in now takes in everything under a path it names, with or without `/**`**
  (`engine/scout/kb/{lint_config,privacy,lint_privacy}.py`, `engine/scout/repo_sync.py`,
  `engine/scout/sandbox/note_reads.py`, `engine/scout/scripts/privacy_migrate.py`). An entry whose last segment has no
  `*` or `?` names a file or a folder: `notes/health`, `notes/health/`, `*/health` and `**/health` keep in
  `notes/health/knee.md`. This covers `local_only_add`, a private `visibility_defaults` entry, `shared_files_add`, a
  delegate's `never` list, and the entries of `federation_ceilings` and `federation_defaults` that narrow a share. An
  entry that ends in a wildcard is unchanged: `notes/*` is one level. A rule that lets a file out (a `normal` default,
  a ceiling, a folder's scope, `allow_unscanned`) still matches only what it spells, so a folder needs `/**` there.
- `scoutctl repo sync` keeps home everything a `local_only_add` entry takes in, whatever `sync_only` lists and
  whether or not Agnes can be told the entry. A delegate's mirror does the same.
- **If your `privacy:` block names a folder without `/**`, its files may be labelled more strictly after this update.**
  The next sync takes any that are now kept home off Agnes's current files. The README says how each form of a path is
  read.
- A note whose header nests lists or maps more than 49 deep, contains itself through an alias, or uses a list or map
  as a key is now unparseable, so private (`engine/scout/yaml_safe.py`). Its own map is level 1, and an alias counts
  as what it repeats, where it is used. Ordinary anchors and aliases read as before.
- The names and aliases of a private note are protected even when its header can't be read
  (`engine/scout/kb/{outbound,privacy,shared_reads,unaccepted}.py`), and so are the shared note a `source:` names and
  the names of an agent's note you haven't reviewed.
- An update that changes how notes are classified makes a delegate's mirror due, with no new commit in the vault.
- The classifier version goes to 11, so cached labels rebuild, and `privacy-corpus.json` gains cases for it. The
  Agnes indexer needs the new corpus and the same matching.
