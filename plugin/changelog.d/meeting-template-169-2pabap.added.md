- **A template for a meeting's home file** (`templates/docs/meeting-home-template.md.tmpl`, #169). Setup and upgrade put
  it at `docs/meeting-home-template.md` in the vault: the calendar match, running themes, key decisions and notes for
  the next session. A briefing copies it when it starts tracking a meeting, and now also adds the meeting to
  `meetings/meetings.md`, the list it finds meetings through. The file is yours to edit: an upgrade never overwrites
  it, and home files you already have are left alone.
- **The knowledge base index links the list of meetings** (`templates/knowledge-base/knowledge-base.md.tmpl`, #169). A
  new vault starts with the row. An upgrade never touches an index that already exists; a later run adds the one row if
  the index has no link to the list.
