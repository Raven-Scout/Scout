- **Bring the notes you already have into Scout** (`scoutctl kb import <folder>`). It copies a folder of Markdown
  notes, such as an Obsidian vault, into `knowledge-base/personal/imported/<name>/`, marked private, with the
  pictures and files they show. Your folder is only read. It shows what would come in and asks first; `--dry-run`
  only shows it.
  - Links between the notes keep working, whatever Obsidian's short links left out.
  - Run it again to bring in only what is new or changed. A copy you edited in Scout is never written over, and one
    whose note you deleted is kept.
  - Notes marked private, and notes that hold what looks like a key, are left out and listed (`--include` brings one in).
  - While a note is private, Scout won't send a message that contains its name. Names Scout already uses in its own
    notes are left out of that; `--open-names` frees them all. The notes stay private.
