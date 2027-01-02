- **Accept, reject and undo agents' proposals in batches** (`engine/scout/delegate_batches.py`).
  `scoutctl inbox review accept --all` shows what it would take, asks for the batch's code, then accepts each item with
  its own commit and the same checks as a single accept. `reject --all` works the same way. A batch takes up to 50
  items; if the set changed since you looked, nothing is accepted.
  - Edits to your notes and whole documents never go in a batch, nor does an item with look-alike letters, hidden characters, very long
    text, text that claims to be verified, a duplicate, an agent's burst of more than 20 within an hour, or an agent
    whose first 10 proposals you haven't decided one at a time.
  - `inbox review show <ULID>` prints one item's exact change, `inbox review batches` lists what you decided, and
    `inbox review undo <ULID>` or `--batch <id>` puts it back, skipping whatever changed since.
- **A task change over the day's limit can be applied now** with `scoutctl inbox review accept <ULID>`. It doesn't
  count toward the agent's limit.
- **Old proposals can expire** (`scoutctl delegate inbox <agent> --expire-after 30d`, `--no-expiry`). Expiring only
  rejects, and nothing expires until you set a limit.
