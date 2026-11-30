- **A front-page section with nothing left keeps its heading and one bullet, `- None right now.`**
  (`templates/docs/kb-page-standard.md`, `phases/core/kb-management.md`). The standard said to write
  "None right now." rather than drop a section, but not in what form, and the v0.18.25 KB-writing gate
  failed a run that answered the page's last open question and wrote "None open." as a paragraph in its
  place. The KB-writing gate's `front_page_no_narration` check (`engine/tests/eval/harness/checks/kb_writing.py`)
  accepts that bullet for an emptied section and fails a dropped section, a bare heading or a sentence,
  with a detail that names the expected bullet. A one-line "none" bullet in other words (`- None open.`)
  passes with a note, since it is neither narration nor regrowth. Real narration fails as before.
  `_None right now._` written as a line now fails too: it is a paragraph.
