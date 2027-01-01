# Memory stores: your notes as files for one agent

Some agents keep their memory in a folder of files and read nothing else. `scoutctl memory` keeps a copy of the
notes one such agent may read in a folder of its own, and brings it up to date when you ask.

It is off until you set a store up, and it goes one way. Nothing an agent writes there comes back into your vault.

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

## When something changes

- **You delete a note, make it private or hide it from the agent:** the next sync removes the file, before it writes
  anything new.
- **You take the agent out of `privacy.delegates`:** the next sync empties the store.
- **The agent changes one of Scout's files:** the next sync puts it back, and keeps the agent's version in your
  vault's git folder (`.git/scout-memory-edits/`), which is never committed or pushed. The last 20 are kept.
- **Your config can't be read:** the sync stops and changes nothing.

`scoutctl memory status` lists your stores and says which are behind the vault. `scoutctl memory unbind helper`
deletes Scout's files there and forgets the store; `--keep-files` leaves them.

## Know before you use it

- A copy is a copy. A removed note is gone from the folder only at the next sync, and Scout can't take back what
  the agent has already read, or what a backup or a git history of that folder still holds.
- If the folder is synced to a cloud service, or its agent uses a hosted model, your notes go there too.
- The files are readable by any program running as you, not only that agent.
