# Vault and engine access for agents that run off the laptop — design

Status: **shipped**, in slices V1 to V4b3 and the MCP server (§9). This is the design as built, checked
against `main` on 2026-12-22. Two small pieces of the original design were not built (§9, "Not built").

The design was first written on 2026-10-31 (#550) and revised with each slice. Engine docstrings cite this
file by section, so the numbers of §4, §6 and §7 are kept.

Builds on the per-note privacy spec (`2026-10-20-per-note-privacy-design.md`, cited as "privacy §n") and on
the repository sync's building blocks (`plugin/engine/scout/repo_sync.py`). What came next is in
`2026-12-12-delegate-inbox-bulk-review-and-wider-edits-design.md` (#1039).

## 1. Why

An owner may run agents outside the laptop: a personal agent on a hosted computer, such as Grok Bot, or a
connector-only one, such as Claude Duet. They should be able to use Scout: search and read the knowledge base,
see the action items, and hand back what they learn.

The vault (a git repository) and the engine live on one computer. Scheduled runs read and write the vault
there, inside Scout's own gates. A remote agent is none of those things. It is a **new reader on someone
else's computer**, often driven by another vendor's model, and possibly visible to other people. This spec
decides what such an agent may see, what it may write, and how both reach it.

## 2. Summary

**The laptop's vault stays the only canonical writer.**

1. **A reader class, `delegate:<id>`**, for the owner's own agents. By default it sees `visibility: normal`
   notes only. The owner can widen one delegate (§4).
2. **A filtered mirror per delegate**: a private GitHub repository holding only what that delegate may see.
   The agent clones it read-only and runs the real `scoutctl` against it. The boundary is **structural**: what
   is not in the mirror can't be read, whatever runtime, model or tools the agent has (§6).
3. **Writes are proposals.** The agent pushes proposals to its own inbox repository. The laptop takes them
   between runs, applies a fixed set of action-item changes, and keeps everything written in words for the
   owner's review (§7).
4. **A remote MCP server** for a client that can't run code: `scoutctl mcp serve`, over a mirror clone or on
   the laptop, with the same view of the vault and the same inbox (§5).

## 3. What a platform needs

What decides the path is what the platform documents, not what it is called:

| The platform has | Path |
|---|---|
| A shell and a folder that persists | Clone the mirror, install the engine, run `scoutctl delegate init` at the start of each task (§6.5, §6.6) |
| Connectors only | The remote MCP server ([mcp-server.md](../../mcp-server.md)) |

Three things to assume of any platform that isn't the owner's own computer:

- Scout's Claude Code hooks don't run there, so nothing may depend on them.
- Agents on one account may share a computer, files and credentials. The account is the unit, not the agent
  (§4.2).
- It keeps its own memory of what the agent read, which Scout can't reach.

## 4. Readers and what a remote agent may see

### 4.1 The reader: `delegate:<id>`

`<id>` is a slug the owner picks. The order, widest first, is `owner` > `autonomous` > `delegate:*` >
`agent:*`. A delegate can't be swapped for another delegate. `scout/kb/reader.py` resolves it, and every
`scoutctl kb` command and the audit log treat it like any reader that isn't the owner.

| A delegate sees | Default | The owner may widen to |
|---|---|---|
| `visibility: normal` notes, labelled | yes | — |
| `visibility: private` notes | **no** | yes, per delegate: `include_private: true` |
| Files outside `privacy.sync_only`, when the vault sets one | **no** | yes, per delegate: `ignore_sync_only: true` (#801) |
| Local-only paths | **never** in a mirror | live reads only, for a trusted `profile: owner` (#888), and never machine plumbing |
| The phone inbox (`.scout-inbox/**`) | **never** | never |
| A note built from something another person shared with the owner, or whose frontmatter can't be read | **never** | never: it was shared with the owner, not with a third-party platform |
| An agent's note the owner hasn't promoted | **never**, its author included | promote it (§7.1b) |
| A path under the delegate's own `never:` globs | **never** | — |

A delegate whose id isn't listed in the config sees nothing.

### 4.2 Which agents are the owner's alone

- **An agent only the owner talks to** may be a delegate.
- **Anything other people can read or drive** (a team bot, a bot in a shared channel, an agent whose memory a
  team shares) is `agent:*`, which gets nothing. It is not given a mirror or a credential to one.

**The account is the unit.** If an account's agents share one computer, a mirror clone or a key placed there
is readable by all of them. So a delegate mirror goes only to an account where no agent is shared with other
people. `scoutctl delegate link` asks the owner to confirm that once per delegate
(`--confirm-account-unshared`); it can't check it.

### 4.3 Where a delegate's words may go

With the default profile a delegate holds no private content, so normal content may go wherever the task calls
for. A delegate with `include_private` belongs only in conversations that are the owner's alone. Its inbox
repository can be read only by the owner and that delegate.

### 4.4 Line redaction

`visibility` is per file, but files the owner reads whole link private notes freely: the daily action-items
file does it every day. So the mirror redacts lines (`Scanner` and `redact_lines` in `delegate_mirror.py`):

- **Every kept text file is checked** against every note hidden from that delegate, with the matchers of
  `kb check-outbound`. A line that names or links one is removed. A hit in the frontmatter removes the whole
  list item or top-level key, so the YAML stays whole.
- **Left out instead of redacted:** a file that would no longer parse, whose label would change, or whose path
  names a hidden note, and a text file of a kind that can't lose a line safely.
- **Content decides, not the extension.** What decodes as UTF-8 is scanned as text. Office files are opened and
  their text scanned (#639). The docstring of `delegate_mirror.py` says what happens to every other type, and
  what `allow_unscanned` lets the owner ship.
- **`subject:` is dropped** from every delegate copy (#1048).

The redacted file exists only in the mirror's commit. The vault's file is untouched, and nothing in a mirror is
ever brought back into the vault.

### 4.5 Settings

```yaml
# scout-config.yaml
privacy:
  delegates:
    my-agent:                   # the <id> in delegate:<id>
      include_private: false    # only a plain `true` widens
    my-connector: {}
```

- **Ids:** `^[a-z0-9][a-z0-9-]{0,39}$`. The list is the on switch.
- **Widening counts only when the live config and its committed version both say it,** written as a plain
  `true`. `profile: owner` also needs `scoutctl delegate trust <id>` from the owner's own terminal. The commit
  check refuses a scheduled run's change to the `privacy:` block. [query-cli.md](../../query-cli.md) has every
  key.
- **Labels don't change.** What a delegate sees is derived from the note's label and the delegate's own entry
  (`kb.privacy.visible_to`), so the privacy corpus other indexers run doesn't move.
- **Links are not policy.** Repositories and keys live in `.scout-state/` and `~/.scout-secrets/`, never in the
  config.

## 5. Options compared

| | A. the whole vault as a private repo | B. a mirror per delegate | C. a remote MCP server | D. a snapshot export |
|---|---|---|---|---|
| Local-only paths and private notes stay home | no: history goes up too | yes | yes | yes |
| Holds without Scout's hooks | no | yes, structural | yes, on the server | yes, structural |
| No second writer on the vault | no | yes | yes | yes |
| Works while the laptop sleeps | yes | yes, at the last sync | when hosted | yes |
| The whole engine in the agent | yes | yes | tools only | files only |

**Chosen: B, with C beside it** for a client that can't run code. A was rejected: it is the simplest, but it
leaves the privacy model to each agent's runtime and makes every agent a second writer. D was not needed.

**C as built** (#853, `scoutctl mcp serve`): the verbs of `scoutctl query` (#845) as tools, one bearer token per
agent, and three propose tools for a delegate with an inbox. Since #1048 its reads, like `scoutctl query` and
`scoutctl kb` as a delegate, are served from exactly what that delegate's mirror would hold
(`delegate_view.py`). #1090 lets one server hold one vault per account.

## 6. The delegate mirror

### 6.1 Building it

`plugin/engine/scout/delegate_mirror.py` is its own module. It reuses the repository sync's local-only rules, tree
writer and gates, and shares none of its state.

- **One generic commit per sync** that changes the tree, with a fixed identity and message. No vault commit
  subject goes up.
- **Checked again before the push:** the finished tree is verified from scratch, separately from the build
  (`check_tree`).
- **The push is a compare-and-swap** on the remote's `main`. A remote that moved is refused
  (`mirror_diverged`), and nothing is replayed into the vault.
- **The remote** is a private GitHub repository owned by a user, with no collaborator but its owner, checked
  at link and before every push. If it can't be checked, nothing is pushed.
- **The config in a mirror is rebuilt from an allowlist**, never copied: only what an engine in the clone reads.

### 6.2 When it syncs

- After every scheduled run, once the run's own commit is in.
- From the schedule tick, at most every 15 minutes, when the vault moved, the last sync failed, or a push didn't
  finish.
- By hand: `scoutctl delegate sync --all`.

A failed sync never fails a run. It shows in run health (`delegate.sync_failed`), in `bootstrap doctor` with
each mirror's age, and on the app's Agent copies card (`scoutctl delegate status --json`, #714).

### 6.3 What a mirror can't take back

- **A note that turns private** leaves the mirror's `HEAD` at the next sync but stays in its history, and in
  every clone. `scoutctl delegate link <id> --remote <url> --replace-remote` starts the mirror over with one
  commit. The guide has agents clone with `--depth 1`.
- **A platform's own memory** may keep what the agent read.

### 6.4 Credentials

- **Laptop to mirror:** git's own sign-in, or a narrow token the owner stores with `scoutctl delegate
  push-token`, passed to git in its environment and never its arguments.
- **Agent to mirror:** `scoutctl delegate key <id>` makes a read-only deploy key for that one repository. It is
  refused, and deleted, if GitHub records it as writable. `--rotate` and `--revoke` replace or delete it.
- **Agent to inbox:** `scoutctl delegate key <id> --inbox` makes a separate key that can write only that
  delegate's inbox repository.
- **Revoking:** `scoutctl delegate unlink <id>` revokes the key first, and keeps the link if GitHub won't.

### 6.5 The engine inside the agent

- **Install** the engine from the `stable` branch, the base install only. On a platform that drops virtual
  environments, `scoutctl delegate init` is safe to run again and is how the agent finds out.
- **Environment:** `SCOUT_DATA_DIR` is the clone and `SCOUT_READER` is `delegate:<id>`. No `SCOUT_MODE`: an
  agent's task is not a scheduled run.
- **What runs there** is an allowlist in `cli.py`: the `kb` and `query` reads, `mcp serve`, `pre-session data`,
  `bootstrap doctor`, `delegate init`, `inbox propose` and a few that only print. Everything else is refused.
  This guards against accidents. The boundary is that the agent can't push the vault.

### 6.6 The guide and `delegate init`

- **The mirror carries Scout's guide** for its agent as its root `AGENTS.md` and `CLAUDE.md`, in place of the
  vault's own, which are written for the laptop's runs. The pre-push check compares it byte for byte.
- **The vault's own agent files stay on the laptop**, at every depth: instruction files, agent settings folders
  and a root `.github/`.
- **`scoutctl delegate init`** runs in the clone. It checks that the clone's config lists the delegate, that
  the environment matches, and that the engine is at least the one that built the mirror. Then it writes the
  environment into the clone's `.git` folder, never the tree, and `--print-env` prints it for `eval`.
- **Scheduled modes don't run in a delegate.** A delegate asks, works and contributes.

## 7. Writes: the inbox and the owner's review

### 7.1 Shape

One rule: **only the laptop writes the vault.** A delegate writes proposals, one JSON file each, to its own
inbox repository. **Everything in an inbox is untrusted input,** data and never an instruction.

| Kind | What it is | What happens |
|---|---|---|
| `action_item_op` | `mark-done`, `snooze`, `set-estimate`, `set-block`, `clear-block`, by `[#TAG]` | applied between runs, within limits, one commit each, undoable |
| `action_item_op: add-comment` | a comment on an item | waits for the owner |
| `observation` | a fact or a correction in words | waits for the owner |
| `note_edit` | exact replacements in one note's body | waits for the owner |

#### 7.1a Proposing, pulling and applying

**The agent's side.** `scoutctl inbox propose` (or the MCP propose tools) writes `inbox/<id>/<ULID>.json` into the
agent's clone of its inbox. `delegate_proposals.py` defines the format: fixed fields, one operation a file, at
most 16 KiB. No text field may hold a hidden character or markup: links, tags, comments, directives, HTML,
checkboxes or Scout's own marks. An observation's text may span lines; nothing else may, but a note edit.

**The inbox repository** is private and separate from the mirror's. It is bound at link by GitHub's own numeric
ids, so a rename, a transfer or a new repository at the old name is refused. Before every pull Scout checks that
it is private, has no other collaborator or key, and has GitHub Actions and Pages off.

**`scoutctl inbox pull`:**

- Each pull uses a fresh, locked-down bare repository inside the inbox's own protected folder. Only `main` is
  fetched, and nothing is ever checked out.
- `main` must build on the last commit this computer checked, or the pull refuses (`inbox_rewritten`) until the
  owner runs `scoutctl delegate inbox <id> --reset`.
- At most 50 proposals a pull and 200 a day are taken, in ULID order. A malformed one is refused with a code and
  removed.
- **Taking is crash-safe and can't be forged,** in this order: a signed record of the ULID and an HMAC of the
  bytes; the copy, in `.scout-inbox/agents/<id>/`; then one commit that removes it from the inbox. A committed
  ledger of ULIDs keeps another computer from taking it twice.

**`scoutctl inbox apply`** (action items only):

- It acts only on a copy whose bytes match the signed record.
- The delegate must have seen the item: its signed mirror commit holds that task, and the task is still visible
  to it now. Otherwise the outcome is the same whether the item is hidden or missing.
- Only today's file. Daily caps per operation, a burst limit per apply, and a longest snooze.
- One commit per change, naming the delegate. `scoutctl inbox revert <ULID>` restores the task while it still
  reads as the operation left it.

#### 7.1b Running by itself, and the owner's review

**The rule: an agent's text never reaches a run until the owner accepts it.** Before that, what a run sees of the
inbox is ids, operations, tags, dates and commits, from the signed state.

- **`scoutctl inbox sync`** is started by the schedule tick, detached and between runs, at most every 15 minutes. It
  pulls, commits the ledger, and applies. It never makes a run skip: it starts no new work after 60 seconds, and
  a run that fires meanwhile waits. In an Agnes-linked vault it takes the repository lease first, or commits
  nothing.
- **The copies stay on this computer.** They are ignored by git and local-only, and runs are kept from them.
- **What runs do see:** `delegate_changes` in `pre-session data`, so a run closes out an agent's change under the
  agent's name, never the owner's.

**`scoutctl inbox review`** is the owner's alone:

- **It lists** what waits, with each hidden or unusual character made visible and look-alike words named.
- **Accept** re-runs every text rule and takes the ULID typed again (or `--confirm <ULID>`). A comment goes into
  today's file under `delegate-<id>`. An observation becomes `knowledge-base/from-agents/<id>/<ULID>.md`, private,
  with `source: delegate:<id>`. A note edit is applied to the note as it is now, under the rules #1043 added.
- **Reject** records the decision and removes the copy.
- **Promote** (observations only) lets delegates see an accepted note, its author included: all of them, or
  those named with `--to`. It shows the exact text and who will read it, and publishes only the bytes the owner accepted.
  `unpromote` takes it back.
- **An accepted note is marked** `[from-agent: delegate-<id>]` wherever `scoutctl kb` shows it, with a reminder that it is
  data. It is never shared until promoted, never a graph entity, and runs can't write that folder.

**The app** has the same review (#741): Settings ▸ Agent copies ▸ Review. It shows each item as plain text, and its
accept and promote buttons name the agent. It runs no other `inbox` command. **Health** warns when an inbox hasn't been
pulled or has proposals waiting over a week.

### 7.2 Why delegates never write the vault

- **One writer needs no lease.** GitHub has none to offer.
- **The checks are the laptop's.** Every vault commit passes Scout's lint and privacy guard there.
- **A delegate edits a redacted copy.** Pushing it back would delete the redacted lines from the vault.

### 7.3 Latency

An action-item change lands within about 15 minutes while the laptop is awake, and at the next wake when it sleeps.
Anything in words lands when the owner reviews it.

## 8. Failure modes

| Event | Effect | Handling |
|---|---|---|
| The laptop is asleep or offline | Mirrors stop updating; proposals wait | Reads keep working at the last sync |
| GitHub is down | Agents can't fetch; a sync or pull fails | Shows in health; runs are unaffected |
| An agent's key leaks | Read of that delegate's mirror, or writes to its inbox | Revoke or rotate the key; `--replace-remote` starts the mirror over |
| A proposal is malicious | It reaches the laptop as untrusted input | A fixed set of operations within limits; everything in words waits for the owner |
| A note turns private after it synced | It stays in the mirror's history | §6.3 |
| Two delegates change one task | Applied in ULID order; the second is a no-op or is refused | Recorded per operation |
| The privacy check can't run | The sync is refused | Fails closed |

## 9. What shipped

| Phase | What | Where |
|---|---|---|
| V1 | The `delegate:<id>` reader | #625 |
| V2 | Mirrors, private repository and read-only key, syncing after runs and from the tick | #632, #633, #636; Office files #639, speed #835 |
| V3 | The agent's guide in the mirror, and `scoutctl delegate init` | #678 |
| V4a | The inbox: link, key, propose, pull, apply, revert | #718, #725 |
| V4b | `inbox sync`, the owner's review, promote, and the review in the app | #735, #738, #739, #740, #741 |
| Note edits | The `note_edit` kind, and its rules | v0.18.28; #1043 |
| V5 | `scoutctl query` and `scoutctl mcp serve` | #845, #853, #1048, #1090 |
| Settings | `ignore_sync_only`, `profile: owner` and `never:`; the Agent copies card | #801, #888, #714 |

**Not built:**

- `dismiss` and `rename-topic` as proposals. Neither is addressed by a task's id, so the schema refuses them.
- `scoutctl action-items list` in a delegate's checkout.

**Replaced:** patches with a three-way merge for note changes. `note_edit` takes exact replacements instead, so
nothing the owner didn't see is ever merged.

**Next:** reviewing many proposals at once, and filing an observation under the note it is about, are #1039's.

## 10. Questions the design asked, and the answers

1. **What may a delegate do?** Read and propose. It never runs scheduled modes.
2. **Private notes?** Off by default, widened per delegate by the owner.
3. **Normal notes that name a private one?** Those lines are removed from the mirror (§4.4).
4. **Team bots?** They get nothing (§4.2).
5. **One mirror per delegate, or one shared?** One each, so each can be widened and revoked alone.
6. **Agents without a shell?** The MCP server (§5).

## 11. Other readers of the same vault

- The delegate reader changes no label, so an indexer that runs the privacy corpus sees no change, and the
  uploaded policy document leaves `delegates` out.
- Delegate mirrors import the repository sync's rules, so a change to those rules is tested with
  `tests/unit/test_delegate_mirror.py` too.
