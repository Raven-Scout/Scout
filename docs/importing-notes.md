# Bringing your own notes into Scout

If you already keep notes as Markdown files, in Obsidian or in a plain folder, `scoutctl kb import` copies them into
Scout's knowledge base, so your scheduled runs know what you know.

```bash
scoutctl kb import ~/Documents/Notes --dry-run   # show what would come in
scoutctl kb import ~/Documents/Notes             # show it, ask, then import
```

Your folder is only ever read. To keep Scout up to date with it, run the same command again: only new and changed
notes come in.

## What comes in

- Every `.md` file, in your own folders, under `knowledge-base/personal/imported/<name>/`. `<name>` is your folder's
  name; `--name` picks another.
- The pictures, PDFs and recordings those notes link to, up to 10 MB each.
- Links. `[[Note]]`, `[[Folder/Note#Heading|text]]`, `![[picture.png]]` and `[text](Note.md)` point at the copies. A
  link to something that doesn't come in stays as you wrote it.
- Your properties, under `original:` in each copy. Scout doesn't act on them: a note of yours that says `type: task`
  doesn't become a task.

## What stays behind

The preview lists each of these with the reason:

- notes in a folder named Private, or with `private: true` or `visibility: private`;
- notes that hold a key or token of a kind Scout recognises (it doesn't spot an ordinary password);
- files that end in `.markdown` instead of `.md`;
- files that aren't text, are over 1 MB, are links to somewhere else, or are still in iCloud;
- what you name with `--exclude`, such as `--exclude Templates --exclude 'Daily/2024-*'`.

`--include` takes the same paths and patterns, and brings in a private or key-holding note anyway; the preview names
the ones that hold a key. Dot-folders (`.obsidian`, `.trash`) are never read.

## Private

Every copy is private: your scheduled runs read it, and it never goes to a shared place such as Slack. An agent sees it
only if you allowed that agent private notes, and Agnes gets it if you linked this vault. The preview says which.

A private note's name is private too: Scout refuses to send a message that contains one, and leaves out the lines that
say it when it shows your vault to an agent that may not read private notes. For notes called "Berlin" or "Machine
learning" that gets in the way, so a name Scout already uses in its own notes isn't treated so, and the preview counts
the ones that are. This goes name by name: a note called "Fertility clinic" with the alias "Berlin" keeps its own name
private. `--open-names` frees them all, on the first import or any later one. A note whose file name is free gets a few
letters after it, as in `Berlin-1a2b3c4d.md`; so does one whose file name holds a character such as `?`, which stays
private under its real name.

## Changing things in Scout

- **You edited a copy**, or a run did: it is never written over, and the preview names it. To
  take your note's version again, delete the copy and commit that, then import.
- **You moved a copy** elsewhere in Scout's folder: it is still found and kept up to date.
- **You deleted a note** from your folder: Scout keeps its copy, and the preview names it.
- **You moved or renamed your folder**: add `--moved` with the `--name` it was imported under.
- **You want to undo an import**: the command prints the `git revert` that does it.

Agents' own memory files are a different thing; this command is for notes you wrote.
