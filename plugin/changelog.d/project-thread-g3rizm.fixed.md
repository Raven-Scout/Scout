- **Action item edits no longer get lost or land in the wrong place** (`engine/scout/action_items/`).
  - Edits made at the same moment (`mark-done`, `snooze`, comments, plan markers, `fit`, `archive-stale`) take
    turns on a short lock, so each one is saved. One that can't get its turn within 10 seconds fails with an
    error and changes nothing. A scheduled run doesn't hold the lock while it works.
  - A task has one snooze date. Snoozing it again replaces the date and clears any old duplicates.
  - A comment is one line under its task. Line breaks become spaces, so the rest of the text can't spill out or
    turn into a new task. An empty comment is refused.
  - `add-comment --author` writes the name as one word, as the app does ("Priya Example" becomes
    `Priya-Example`), so `edit-comment` and `delete-comment` find the comment.
