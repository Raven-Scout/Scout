# One MCP server, one vault per account

Status: design, 2026-12-17. Piece 3 of the plugin-publishing plan. Builds on `scoutctl mcp serve` (#853), the
engine-version handshake (`scout/mcp_handshake.py`) and the one vault resolver (#946).

## Goal

Today `scoutctl mcp serve` serves one vault. Every token in its token store is an agent of that one vault's owner.
To host Scout for more than one person, one server process must serve many vaults:

- each bearer token maps to exactly one account, so to one vault and one reader scope;
- no request can reach another account's notes through any tool, cache, link, symlink or proposal;
- the token-to-vault mapping is a small interface that the accounts database and OAuth sign-in (later pieces, which
  wait on decisions about login, domain and owner) can plug into without touching the tools.

Single-vault mode (`--tokens` / `SCOUT_MCP_TOKENS` with `--repo`) keeps working exactly as it does today.

Out of scope: OAuth, an accounts database, sign-up and sign-in, hosting, per-account quotas and billing.

## The mapping: a grant per token

A token resolves to a **grant**:

```python
@dataclass(frozen=True)
class Grant:
    account: str              # "" in single-vault mode
    agent: str                # the agent id the token was made for
    vault: Path               # resolved, absolute
    env: Mapping[str, str]    # what the call reads under: the server's env + this account's pins
    inbox: Path | None        # the agent's inbox clone, when it may propose
```

The reader a call runs as is still decided per call, exactly as now: `reader_for(grant.agent, grant.vault,
grant.env)`. That reader is a function of the token alone (its account's vault and policy, its agent, and the
mirror's delegate), so a token has exactly one reader scope. A client's word never enters into it.

The store is an interface:

```python
class GrantStore(Protocol):
    def authenticate(self, token: str | None) -> Lookup: ...
    def grants(self) -> list[Grant]: ...  # one per (account, agent), for the startup report

@dataclass(frozen=True)
class Lookup:
    grant: Grant | None
    refused: str | None = None   # "missing" | "unknown" | "expired" | "revoked" | "unavailable" | "unsafe"
    account: str | None = None   # an expired, revoked or unsafe token's account, for the server's log only
```

Two implementations ship now, both in `scout/mcp_accounts.py`:

- `SingleVaultGrants(vault, tokens, env, inboxes)`: today's `TokenStore` and vault, every grant with account `""`.
  `ScoutMCP(vault, tokens, env, ...)` builds it, so existing callers and tests change nothing.
- `AccountsFile(path, env)`: a file of accounts, below. `scoutctl mcp serve --accounts <file>` (or
  `SCOUT_MCP_ACCOUNTS=<file>`) serves it.

The accounts database later implements the same `authenticate` over its own table, and an OAuth piece only has to
turn its access token into the same lookup. Nothing below `ScoutMCP.handle` knows where a grant came from.

### The accounts file

YAML (JSON is valid YAML), versioned:

```yaml
schema_version: 1
accounts:
  - id: alex                       # lower-case letters, digits, hyphens; at most 40
    vault: /srv/vaults/alex        # absolute; a delegate mirror clone (HEAD commits its manifest)
    inboxes:                       # optional: agent -> its inbox clone, so it may propose
      duet: /srv/inboxes/alex-duet
    tokens:                        # every one for the mirror's delegate
      - agent: duet
        sha256: 3f9a…              # 64 hex digits, from `scoutctl mcp token`
        expires: 2027-03-01T00:00:00Z   # optional, ISO 8601 with a zone
      - agent: duet
        sha256: 81c0…
        revoked: true              # optional: refused, and logged as revoked
```

Only token hashes are kept, as with `--tokens`. Loading refuses (exit 2 at startup, `unavailable` on a reload):

- a missing or other `schema_version`, an unknown key, a bad account or agent id, an account id given twice;
- a vault that isn't absolute, isn't a folder or holds no `scout-config.yaml`;
- **a vault that isn't a clone of its own**: its `.git` must be a folder. With a gitfile (a worktree, a separate
  git dir) the server can't see a pull, and with no `.git` git would read a repository above the vault;
- **a vault that isn't a delegate mirror clone**: HEAD commits no `.scout-state/delegate-mirror.json` (a plain
  file, mode 100644) written by `scoutctl delegate sync`, the working tree's differs from it, or it names no valid
  delegate. An uncommitted manifest is no mirror's. A hosted account serves the filtered mirror its
  owner's Scout pushes, never a whole vault (ported from #1138);
- a token for any agent but the mirror's delegate: a mirror holds one delegate's view, so any other agent would
  read it as that delegate;
- **two accounts whose vaults are the same folder, or one inside the other** (resolved, so a symlinked spelling of
  one vault can't pose as another). A search of the outer vault would walk the inner one's notes;
- a hash that is listed twice anywhere in the file, even under two accounts: one token, one vault;
- an `expires` without a zone or that doesn't parse;
- a vault whose state folders aren't plain (see "The state folders" below);
- an accounts file, or its folder (both the link's and the target's when the file is a symlink), owned by anyone but the server's user or root, or writable by its group or
  everyone: the server re-reads it on every change, so whoever can write it can give any token any vault.
  `mcp check-accounts` only warns about this, as whoever checks a file may not be the user who serves it;
- an inbox for an agent the account has no token for, a folder that isn't an inbox clone (the same check as
  `--inbox`), one clone given to two agents, and any clone inside any account's vault or any vault inside a clone.

An account may have no tokens (all its clients cut off at once). A file with no accounts is refused at startup.

There is no per-account `reader`: an account reads its mirror as the mirror's delegate, which already is the
narrowest view its owner pushed, and `reader_for` takes no narrower reader for a delegate's agent.

### The state folders

The server writes in the vault it serves: the kb read log (`.scout-logs/`), the privacy index and the relate and
ledger caches (`.scout-cache/`), and reads the mirror manifest (`.scout-state/`). These folders are hardened: the
server serves an account only while each of them that exists is a real folder with no symlink at any depth. This is checked at load (the file is refused) and on every request (that account's tokens
get `503` with "this account can't be served right now"; every other account is served as usual). Per request it
costs a few `lstat`s: the folders are walked again only when one of them, or the clone's `.git/index` or
`.git/HEAD`, changed, as only a pull or checkout brings the owner's files in. Only a pass is kept: while an account
is refused it is checked again on every request, since a pull writes the tree and index before it moves the branch
ref, and a request in between must not keep its refusal once the ref moves. The same check re-reads the mirror
manifest, so a pull that makes the clone another delegate's mirror, or no mirror, refuses the account until the
file is reloaded. The log says why once each time it changes, and again when the account is served again.

Hosted clones should be checked out with `core.symlinks=false`, so a committed link is a plain file. A proposal
is written into the inbox clone by descriptor with no link followed (`inbox_folder_unsafe` otherwise), as before.

### Unknown, revoked, expired: one answer

A missing, unknown, expired or revoked token all get the same `401` with `WWW-Authenticate: Bearer realm="scout"`
and the same body, so a client learns nothing about which tokens exist. Only the server's log tells them apart: an
expired or revoked token's line names its account and agent, an unknown one names nothing. The token itself is
never logged, and a path token never reaches the request log (unchanged).

A token's expiry is checked on every request against the clock, not at load: an expired token stops working at
its time without a reload.

### Revoking without a restart

`AccountsFile` checks the file's `stat` (inode, size, mtime, ctime) on every request and reloads it when any of
them changed, under a lock, before the request is authenticated. Deleting a token's line, setting `revoked: true`,
removing an account or moving its vault applies to the next request.

A reload that fails (a typo, a half-written file, a check above) **fails closed**: every request gets `503` with a
JSON-RPC error saying Scout can't check tokens right now, until the file loads again. Keeping the old mapping
would silently ignore a revocation the operator just tried to write. The failure is logged once per change of the
file, with the reason. Write the file atomically (write a temp file, then rename); `scoutctl mcp check-accounts
<file>` checks a file and prints what each token would read, without serving.

A reload that adds an account, an agent or a vault prints the startup report's line for each new grant and runs
the version handshake against each new vault, as at startup.

Single-vault mode reads its tokens once at startup, as it always has.

## Per-request state replaces process-wide vault state

`ScoutMCP` keeps no vault of its own any more. `handle` authenticates the request to a `Grant` and passes it down:
`dispatch(grant, …)`, `call(grant, …)`, `_read(grant, …)`, `propose(grant, …)`. Every place that read
`self.vault`, `self.env` or `self.inboxes[agent]` reads the grant's instead:

| Was | Now |
| --- | --- |
| `self.vault` (reads, policy fingerprint, audit, note-edit checks) | `grant.vault` |
| `self.env` (reader resolution, the proposal's env) | `grant.env` |
| `agent in self.inboxes` (which tools are offered, `known_delegate`) | `grant.inbox is not None` |
| `self.inboxes[agent]` (where a proposal is written and pushed) | `grant.inbox` |
| `self._clone_locks[agent]` | a lock per resolved clone path, made on first use |

A grant's `env` is the server's environment without its own `SCOUT_DATA_DIR`, `SCOUT_READER` and
`SCOUT_INBOX_DIR`, then `SCOUT_DATA_DIR` set to the account's vault and `SCOUT_READER` to the mirror's delegate.
The server's own reader no longer caps an account: the mirror's delegate does,
and a process-wide inbox or reader never reaches one (ported from #1138). Nothing in the read path
falls back to the working directory or `~/Scout`: every verb takes the vault as an argument, and the server never
calls the vault resolver per request.

The proposal lock is per account (`_locks`, made on first use; account `""` in single-vault mode): proposals
still go one at a time within an account, but one account's slow push never makes another's wait or answer busy
(ported from #1138).

## Caching and its isolation

The server's own caches are keyed by call:

- `_running` (a call in flight, shared by a client's retry), `_waiting` and `_late` (an answer kept for a retry
  after the client gave up) were keyed by `(agent, tool, arguments, reader, policy fingerprint)`. Two accounts
  can both have an agent called `duet` that reads as `delegate:duet` under the same default policy, so that key
  would hand account A's kept answer to account B's identical call. The key becomes
  `(agent, tool, arguments, reader, policy fingerprint, account, vault)`, with the vault resolved. The account
  alone would do today; the vault too means an account whose vault is moved never gets the old vault's answers.

The engine's caches below the server are already per vault, which this design relies on and the tests check:

| Cache | Keyed by |
| --- | --- |
| privacy index, note index, graph snapshot, relate cache | files under each vault's own `.scout-cache/` |
| delegate views (`scout.delegate_view`) | files under each vault's own `.git/scout-delegate-views/` |
| `delegate_view._HISTORY` | the vault's resolved path |
| `ontology._CACHE` (parsed frontmatter) | the KB root's absolute path |
| `read._LABELS_LOCKS` | the vault |
| `lru_cache`s (`norm_target`, `_word`, `_facts`, the engine policy, code hashes) | pure functions of their argument: nothing from one vault can come out for another's input |

A new process-wide cache in the read path must be keyed by the resolved vault; the isolation tests below run every
tool against two vaults in one process and would catch one that isn't.

## Path containment per vault

Every path a client names (`get`'s and `links`' ref, `list`'s folder, `propose_note_edit`'s path) is resolved
against the grant's vault, never against anything else:

- `read_file` resolves the path, symlinks and `..` included (`privacy.normalize_rel`), and refuses anything outside
  the vault root as `bad_path`, before it opens a file and whatever the file is. An absolute path into another
  account's vault is refused the same way.
- The walk behind `search`, `list` and `info` never follows a directory symlink and skips symlinked files, so a
  symlink inside vault A to a note or folder of vault B is never listed, searched or counted.
- `list` takes folder names only (no `..`, no globs, no hidden parts).
- `changes` lists the paths a commit touched; it now leaves out a path that is, or lies under, a symlink in the
  vault's working tree now (not in the commit), as every other verb does. Before, an owner-view reader saw the symlink's own name (never its target's
  text) in the commit that added it.
- `links` and `related` resolve names in the vault's own graph: a `[[wikilink]]` in A naming a note that only B has
  stays unresolved and never yields B's path, title or lines.
- A delegate reads its view, built from its own vault's `HEAD` under that vault's `.git`.
- A proposal is written only to the grant's own inbox clone, and a note edit is checked against the grant's own
  vault.

Vaults may not overlap (load check above), so "inside vault A" never includes B.

## Audit logging per account

- Each read and proposal is audited as now, into the account's own vault (`.scout-logs/kb-reads.jsonl`), with the
  agent and reader, counts and labels, never a note's text. One account's audit never lands in another's vault.
- The server's log line per call gains the account: `call search alex/duet scope=kb limit=10: ok in 120ms (...)`.
  In single-vault mode it is unchanged (`call search duet ...`). It shows only shaped arguments (scope, limit,
  hops, since, max_bytes), never a query, a ref, a path or a note's text, as now.
- An expired or revoked token is logged as `auth refused: expired token (<account>/<agent>)` (or `revoked`). A file
  that doesn't load, and an account refused for its state folders, are logged by the store once each time the
  reason changes, never once per request. A missing or unknown token adds no
  line beyond the request log's `401` (a scanner would fill the log otherwise, and there is no one to name). A
  reload is logged with the account count; a failed reload with its reason.
- The startup report prints one line per account and agent with the view its tokens get, as it does per agent now.

- Since 2026-12-24 the server also keeps a log of calls per account, outside every vault: see the next section.

## Limits and the log of calls (added 2026-12-24)

**Limits** (`scout.mcp_limits`). A grant carries its account's `Limits`: the defaults, then the file's top-level
`limits`, then the account's own. They count per account and not per token or person, since it is the account that
shares the server with others.

- `requests_per_minute` and `proposals_per_hour` are buckets that refill evenly (`Meter`). A request is counted once it
  is authenticated and before it is read. A refused tool call is a tool error and not a 429, because clients show a
  model the first and often hide the second.
- `calls_at_once` is a slot per running read (`Slots`), taken before the read joins the worker pool, so a waiting call
  holds no worker. The slot is the read's, not the client's: a read whose client gave up still uses a worker and keeps
  its slot. Asking again for a running or kept answer needs no slot. The most it may be is the size of the pool.
- There is no "no limit": one account without one can use up the server. A bad `limits` block refuses the file.
- Counts are in memory. With more than one server process each would count for itself.

**The log of calls** (`scout.mcp_audit`), `<audit folder>/<account>.jsonl`. `kb-reads.jsonl` answers "how much of the
notes did a read return", for the owner of a vault. This one answers "who used this server, when, and what came of it",
for whoever runs it, and differs on purpose:

- It is outside the vault. A vault is a clone of what its owner pushes: a log in it can be overwritten by a pull and
  goes when the clone is made again.
- It has the calls that never reached a note: over a limit, busy, a token or link that no longer counts.
- It holds no arguments, not even as a hash, since a short search can be guessed from its hash. Tool and method names
  the server doesn't have are `?`, and an error is its fixed kind.
- Refusals that can be repeated at will are written once a minute with a count, and each file is capped with one older
  copy, so no account can fill the disk.
- The server won't start without it. A write that fails later doesn't fail the call: a full disk shouldn't cut everyone
  off, and the server's own log says that rows are missing.

## Handshake and the doctor

In accounts mode the server runs the engine-version handshake against every account's vault at startup and logs
each, and against each vault a reload adds. It writes no status file for the doctor: that file describes one vault on the owner's own machine, and a
hosted multi-account server is neither. Single-vault mode writes it as now.

## What stays the same

- `scoutctl mcp serve --tokens/--inbox/--repo` and `SCOUT_MCP_TOKENS`/`SCOUT_MCP_INBOXES`: unchanged, and refused
  together with `--accounts`.
- The transport (stateless JSON streamable HTTP, no session id), the tools, their arguments and answers, the
  envelope, the origin check, the timeouts, the propose flow.

## Known limits, for later pieces

- The worker pool is still shared: with the default limits, two accounts that each run two slow searches fill it, and a
  third account's calls then wait. More workers, or a smaller `calls_at_once`, moves that point.
- `expires` and `revoked` live in the file; the accounts database will own them.
- Path tokens (`/mcp/<token>`) remain for clients that can't send a header; OAuth replaces them later.
- A reload checks every account's vault, so a vault that fails a check then (its manifest, its state folders)
  refuses the whole file until it is fixed or its account removed. Between reloads the per-request check refuses
  only that account. Telling one account's vault problem from the file's own belongs with the accounts database.

## Tests

`tests/unit/test_mcp_accounts.py`, on three temp vaults with made-up notes that exist (an empty vault proves
nothing): each vault's notes carry a canary word unique to that vault, and every test checks the other vaults'
canaries never appear in an answer.

- **Every tool**: `info`, `search`, `get`, `list`, `links`, `related`, `changes` and the three propose tools as
  A's token: B's canaries, paths and titles never appear; A's own do. Then the same as B.
- **Search ranking and caches**: the same query from both accounts, from the same agent id, back to back, so a
  shared call key or kept answer would show; a kept (`_late`) answer of A's is never served to B's identical call.
- **`related` / `links` across vaults**: A links to a name only B has; it stays unresolved.
- **Symlinks**: a file symlink and a folder symlink inside A pointing into B, and `..`/absolute refs at B's notes:
  never read, listed, searched or linked.
- **Concurrency**: many calls from A and B at once on several threads; each answer holds only its own vault.
- **A token swapped mid-session**: A, then B, then A again on one connection's requests, and a path token with
  another account's bearer header: each request reads only its own token's vault.
- **Tokens**: unknown, expired, revoked, missing and non-bearer get the same `401`; expiry applies without a reload; editing,
  revoking and removing apply on the next request; a broken reload answers `503` until fixed.
- **Loading**: every refusal listed under "The accounts file", an uncommitted or edited manifest, and a file or
  folder someone else may write.
- **State folders**: each of them a symlink, or holding one, refused at load; the same after load refuses that
  account's next request only and nothing is written through it, and the account is served again once fixed. A
  link in an inbox clone refuses the proposal.
- **Proposals**: a delegate of A proposes into A's inbox only; B's identically named agent without an inbox
  isn't offered the tools.
- **Single-vault mode**: the existing `test_mcp_server.py` and `test_mcp_propose.py` pass unchanged.
