# Asking Scout from another agent: `scoutctl query`

Scout's knowledge base is a set of plain Markdown notes your scheduled runs keep current: projects,
people, decisions, meetings. `scoutctl query` is how another agent on your computer reads it. Codex,
Gemini CLI, Antigravity, Claude Code outside the Scout plugin, or anything else that can run a command
asks a question and gets one JSON document back.

It is the command-line half of Scout's query interface. For a client that can't run a command, such as a Claude chat, `scoutctl mcp serve` offers the same verbs as a remote MCP server: see [mcp-server.md](mcp-server.md).

## The verbs

Every call names the agent that is asking, with `--as <agent>` or `SCOUT_AGENT`.

```bash
scoutctl query info    --as codex                       # who you are, your view, notes you can see per folder
scoutctl query search  "pricing rollout" --as codex     # notes that best match some words, best first
scoutctl query get     "Widget" --as codex              # one note by name, alias, slug or vault path
scoutctl query related "Priya" --hops 2 --as codex      # entities linked by typed relationships
scoutctl query changes --since 2026-12-01 --as codex    # what changed since then, newest first
scoutctl query list    knowledge-base/projects --as codex   # a folder's notes and subfolders
scoutctl query links   "Widget" --as codex              # what a note links to, and what links to it
```

| Verb | Options | Exit 1 means |
|---|---|---|
| `info` | | (never) |
| `search <words>` | `--in kb\|projects\|people\|topics\|sources\|meetings\|action-items\|all` (default `kb`), `--limit 1-50` (default 10) | no note matched |
| `get <name or path>` | `--max-bytes N` (default 60000) | no note by that name |
| `related <name>` | `--hops 1-3` (default 1) | no such entity |
| `changes` | `--since` a duration (8h, 2d, 1w), a date (2026-12-01) or a commit's full 40-character sha HEAD has (default 2d; no other revision names), `--limit 1-200` (default 30) | nothing changed that it sees |
| `list [folder]` | `--limit 1-500` (default 100); the folder defaults to `knowledge-base` | nothing it sees there |
| `links <name or path>` | `--limit 1-200` (default 50) | no note by that name |

All verbs take `--text` (lines for a person instead of JSON) and `--repo <vault>`. Without `--repo`
the vault comes from Scout's configuration, the same way `scoutctl kb vault` finds it: never from the
folder the agent is working in. In a scheduled run, or for an agent pinned with `SCOUT_READER`, `--repo`
may only name that same vault: any other folder is refused (exit 3, `vault_refused`).

`search` takes plain words, not a regex. A note ranks higher the more of the words it holds, when the
words are in its path, when it is a canonical project, person or topic note rather than an archive or a
run log, and then by how often they appear. Each result carries up to three matching lines.

For the owner's own agent (`profile: owner`, trusted) the answer comes from a word index, and ranks finer: a rare word
counts more than a common one, a word counts more in a title, name, alias or first heading than in the text, and the
page about a thing comes before the pages that mention it. Scout makes that index and keeps it up during searches
([MCP server](mcp-server.md) says where it is and what it holds).

## The output

Every verb prints the same envelope:

```json
{
  "schema_version": 1,
  "command": "get",
  "agent": "codex",
  "reader": "elsewhere",
  "ok": true,
  "ref": "Widget",
  "alternatives": [],
  "results": {
    "path": "knowledge-base/projects/widget/widget.md",
    "title": "Widget",
    "type": "project",
    "status": "active",
    "private": false,
    "freshness": {"last_updated": "2026-11-20", "last_verified": "2026-11-27", "verified_against": ["slack"]},
    "frontmatter": {"name": "widget", "type": "project", "status": "active"},
    "body": "# Widget\n\n...",
    "body_bytes": 1834,
    "truncated": false,
    "matched": {"by": "name", "strength": "exact", "entity": "widget"}
  }
}
```

A failed call keeps the first four keys and sets `"ok": false` with
`"error": {"kind": "...", "message": "..."}`. Exit codes: **0** found, **1** nothing found (or no vault
configured), **2** a bad call, **3** refused.

`freshness` is what makes an answer safe to repeat: `last_verified` is the last time a Scout run
checked the note against its sources. An agent should say how old a note is when that matters, and
carry the note's own hedges (`[unverified]`, "not yet decided") into its answer.

`schema_version` changes only when a key is removed or changes meaning. New keys may appear at any
time.

## What each agent can see

This is the part that matters. Scout does not hand every agent the whole vault.

- **An agent you list** under `privacy.delegates` in your vault's `scout-config.yaml` reads as that
  delegate: normal notes, and private notes only if you wrote `include_private: true`.
- **Any other agent** reads as `elsewhere`: what scout-ask sees from another repository. No private
  note, no local-only path, nothing a colleague shared with you, no phone inbox.
- **Your own agent**, listed with `profile: owner` *and* trusted with `scoutctl delegate trust <agent>`,
  reads as you: private notes, and the paths you keep home with `local_only_add` (say, a `personal/`
  folder you keep off Agnes). Use it for an agent that works for you alone, not one a teammate or a
  shared tool runs. Everything in `local_only_add` counts, finance or other sensitive folders
  included: list what this agent must never read under its `never:`.
- **No agent** ever sees machine plumbing (`local_only.always`: `.env*`, `.scout-state/`, logs), a
  note holding someone else's shared content, or the phone inbox, whatever you list. Only an owner
  profile sees the rest of what's local-only.
- **`never:`** lists globs one agent never sees, whatever else it may read. Any listed agent takes it.

```yaml
# scout-config.yaml
privacy:
  delegates:
    codex: {}                 # normal notes, the same as an unlisted agent
    claude-code:
      include_private: true   # also your private notes
    duet:
      profile: owner          # your own agent: what you see, minus plumbing and the phone inbox
      never: ["finance/**"]   # still kept from this one
```

`profile: owner` takes two steps, because a scheduled run can edit (and commit) `scout-config.yaml`.
Write the profile in the config, then trust that agent once from your own terminal:

```bash
scoutctl delegate trust duet
```

The grant lives in your owner store (`~/.local/state/scout/`), which no run can write, and
`scoutctl delegate trust` refuses inside a run. Until both are there the agent reads as a plain
delegate, and `scoutctl query info --as duet` and `scoutctl mcp serve` say so: `profile: owner in
config, but not trusted`. `scoutctl delegate untrust duet` takes it back from the next request.
To demote an agent, run `untrust` as well as removing `profile: owner`: the grant stays until you do,
and the profile would count again if it came back into the config.

`never:` globs match whatever the case: `Finance/**` also hides `finance/`. An entry whose last part has
no wildcard names a file or a folder and hides everything under it: `finance`, `finance/` and
`*/finance` need no `/**`. `finance/*` hides one level only. A delegate id written
twice under `privacy.delegates`, or an entry that repeats one of its own keys, drops that agent, with
a warning: the second value would otherwise replace the first without a word. The
`privacy-policy.json` that goes to Agnes leaves `delegates` out, and a delegate's mirror names only
that delegate, so neither carries the profiles or the `never:` lists. `scout-config.yaml` itself
does, though: if your `privacy.sync_only` lets the config go to Agnes, its whole `privacy:` block
goes with it, and `scoutctl repo` says so when it lists what an upload holds.

A `profile` other than `owner` or `delegate`, or a `never:` that isn't a list of globs, is a config
mistake: Scout warns, reads the profile as `delegate`, and hides everything from an agent whose
`never:` it can't read. A delegate's mirror (`scoutctl delegate link`) takes an owner profile as
`include_private` plus `ignore_sync_only` when both your live and committed config say so and you
trusted it; a mirror
sits on GitHub, so local-only paths still stay home, and the owner's agent reads them live through
`scoutctl mcp serve`.

A note an agent can't see doesn't exist for it: `search` and `related` leave it out, `get` by name
finds nothing (exit 1), and `get` by path answers `denied` (exit 3) whether the note is hidden or
missing. A private note an agent *may* see comes back with `"private": true`, and the agent should keep
it out of anything shared.

Every call is written to the vault's audit log, `.scout-logs/kb-reads.jsonl`, with the agent's name, its
reader, and how many notes it returned. The log keeps a hash of the arguments, never the words or paths.

### What enforces it

`--as` is the agent's own word. An agent that runs as your user account could still call
`scoutctl kb read` as you. What holds it is the ambient reader: set `SCOUT_READER=delegate:<agent>`, and
`SCOUT_DATA_DIR` to your vault's path, in the environment you start that agent in (a wrapper script or
launcher), and every `scoutctl` read in it is pinned there. Without `SCOUT_DATA_DIR`, `scoutctl kb` is
refused for a pinned agent (exit 3). `--as` can't name another agent or widen it, and the call is refused
(exit 3) if it tries. A pinned agent that `privacy.delegates` doesn't list sees nothing (`info` reports its view as `"kind": "none"`).
For an agent on another machine, a delegate checkout (`scoutctl delegate init`) is the boundary.

An agent that can only read files can have a copy of what it may see in a folder: see
[Memory stores](memory-stores.md).

## Telling your agent about it

Put something like this in the agent's instructions (`AGENTS.md` for Codex, `GEMINI.md` for Gemini CLI):

```markdown
## Scout

Scout keeps a knowledge base of my projects, people, decisions and meetings. Before answering
"where are we on X", "who is Y" or "what was decided about Z", ask it:

- `scoutctl query search "<words>" --as codex` to find notes, then
  `scoutctl query get "<name or path>" --as codex` to read one.
- `scoutctl query related "<name>" --as codex` for who and what is linked to it.

Say how old the note is (`freshness.last_verified`). Keep anything marked `"private": true` out of
commits, PRs, issues and files. Read the vault only through `scoutctl query`.
```
