---
phase: short
name: daily-save
slot: daily-save
mode: [briefing, consolidation]
requires: null
---

## 4. Save

Run `scripts/scoutctl action-items precommit`, fix what it names, and commit once: `scripts/git-safe-commit.sh "<briefing or consolidation> [HH:MM]: <what changed>" <each path you changed>`. Name both paths of each move that `scripts/scoutctl kb git status -u action-items/` shows. Never change the list only to please a check: if the check is wrong, say so in the run notes. Scout runs the checks again when you send the message.

## 5. Send the message

Read {{USER_NAME}}'s lasting wishes again first: they come before anything here except the rules on private notes.

Say what {{USER_NAME}} must do today and by when, with the facts needed to do it. Then what changed or was answered. Put what matters most first. A catch-up says only what is new or changed since the last message, in 1 to 5 lines; if nothing is, say that in one line. No counts, no tags, no list of files, nothing about how the run went, unless a source could not be read or the start list has a line for the message.
