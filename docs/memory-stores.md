# Memory stores: your notes as files for one agent

Some agents keep their memory in a folder of files and read nothing else. `scoutctl memory` keeps a copy of the
notes one such agent may read in a folder of its own, and brings it up to date when you ask.

It is off until you set a store up. What the agent writes in its own files can come back only as proposals: nothing
reaches your vault until you accept it.

An agent that can run a command or use MCP doesn't need this: let it ask Scout directly, so every answer is
current. See [Query CLI](query-cli.md) and [MCP server](mcp-server.md).

## Set one up

1. List the agent in your vault's `scout-config.yaml` and commit it. That entry decides what the folder may hold
   (see [what each agent can see](query-cli.md#what-each-agent-can-see)):

   ```yaml
   privacy:
     delegates:
       helper: {}
   ```

2. Tie a folder to it. The folder must exist, outside the vault:

   ```bash
   scoutctl memory bind helper --delegate helper --folder ~/agents/helper
   ```

3. Fill it:

   ```bash
   scoutctl memory sync helper --add-ids
   ```

`--add-ids` is needed the first time, and later for new notes. It gives each note the agent may read a `scout_id`
line in its frontmatter and commits that to your vault, so a renamed note stays the same note. Without it, notes
with no id are counted and left out, and your vault isn't touched.

Run `scoutctl memory sync helper` whenever you want the copy brought up to date. `--dry-run` says what would change
and writes nothing. Scheduled runs don't sync it, and can't.

## What the folder holds

```text
~/agents/helper/scout/
  README.md                 what this is, for the agent
  notes/knowledge-base/…    each note, word for word
  entities/priya-….md       each person, project and so on: names, a summary, relationships
```

- **Whole notes.** The text is the note's own. A few `scout_…` lines at the top say which note it is, how old the
  copy is and which other notes it cites.
- **Only what that agent may read** of your last commit, by the same rules as its mirror. A note it can't see isn't
  there, and lines that name one are removed.
- **Only `knowledge-base/`.** Daily lists, logs and drafts stay out.

Scout writes only inside `scout/`. The rest of the folder is the agent's.

## Bring back what the agent wrote

```bash
scoutctl memory import helper --dry-run   # what it would propose
scoutctl memory import helper
scoutctl inbox review                     # read, accept or reject each one
```

`import` reads the markdown and `.txt` files in the agent's folder, outside `scout/`, and turns each new one into a
proposal in the review you already use for agents. `--path notes` reads one folder only. Nothing runs it but you.

- **What you accept** becomes a private note under `knowledge-base/from-agents/`, which no agent sees unless you
  promote it.
- **What you decide stays decided.** The same text isn't proposed twice, and Scout's own text is left out. When the
  agent changes a file, its new text takes the place of a proposal that still waits.
- **Some text is refused**, by the same rules as every agent's proposal: web addresses, links, code blocks, checkboxes
  and HTML among them. A file that breaks a rule is taken section by section, and `import` names each section it left
  out by file and line.
- **At most 50 proposals an import.** Run it again for the rest.

Not read: dot files, links, files over 256 KB.

## A Letta agent

[Letta](https://docs.letta.com/letta-agent/concepts/memfs) keeps an agent's memory in a git repository. Give `bind`
that repository, the agent's `$MEMORY_DIR`, and say so:

```bash
scoutctl memory bind letta --delegate helper --folder "$MEMORY_DIR" --letta
```

Scout then keeps `scout/` in the layout Letta checks, with an index in each folder, and commits each change on its own.
It edits none of the agent's files. In `import`, the agent's `skills/` and `MEMORY.md` indexes are left out.

- **History keeps everything.** A sync deletes a note's file, but the repository's git history still holds the text.
- **A remote needs `--hosted`.** If the repository has one (an agent on Letta's cloud does), the agent sends what is
  committed there to another computer. `bind` refuses until you add `--hosted`, and `sync` refuses if a remote was
  added later.
- **Not while git is busy.** A sync refuses during a merge or a rebase. Run it again afterwards.

## When something changes

- **You delete a note, make it private or hide it from the agent:** the next sync removes the file, before it writes
  anything new.
- **You take the agent out of `privacy.delegates`:** the next sync empties the store.
- **The agent changes one of Scout's files:** the next sync puts it back, and keeps the agent's version in your
  vault's git folder (`.git/scout-memory-edits/`), which is never committed or pushed. The last 20 are kept.
- **What it changed was a note's text:** the sync also proposes the change in `scoutctl inbox review`. Changed words
  come as an edit to that note, which you can accept into it. New lines, a change an edit can't make safely, or a
  change to a note that other agents or people read too, come as an observation with the lines the agent wrote. A copy
  it deleted, or whole lines it only took out, are put back without a proposal. If you changed the note since the last
  sync, the agent's version is only kept, because applying it could undo your edit. A version far larger than the
  note is only kept too, and so are the rest when more than 50 were changed at once.
- **Your config can't be read:** the sync stops and changes nothing.

`scoutctl memory status` lists your stores and says which are behind the vault. `scoutctl memory unbind helper`
deletes Scout's files there and forgets the store; `--keep-files` leaves them.

## Know before you use it

- A copy is a copy. A removed note is gone from the folder only at the next sync, and Scout can't take back what
  the agent has already read, or what a backup or a git history of that folder still holds.
- If the folder is synced to a cloud service, or its agent uses a hosted model, your notes go there too.
- The files are readable by any program running as you, not only that agent.
