- **Rename a note, or merge two notes about the same thing, without breaking links**
  (`engine/scout/kb/rename.py`). `scoutctl kb rename "<note>" "<new name>"` and `scoutctl kb merge "<note>"
  "<note to keep>"` show what would change and ask before they write; `--dry-run` only shows it. Every link to the
  note is updated and its old name stays as an alias. A merge keeps all the text of both notes and the stricter of
  their privacy settings. Links that could mean more than one note, and plain mentions of the name, are listed and
  left alone. The whole change is one save that `scoutctl kb undo` takes back. Scheduled runs can only preview: they
  put the command in the review queue for you.
