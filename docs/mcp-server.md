# Asking Scout from a chat: `scoutctl mcp serve`

`scoutctl query` works for an agent that can run a command on your computer. A Claude chat on the web
or a phone, or any client that reaches tools only through a connector, can't. `scoutctl mcp serve` gives
those clients the same read-only verbs as a **remote MCP server**: you run it somewhere the internet
can reach, and add its URL as a custom connector. A delegate's agent can also propose changes, which you
review (see [Proposing changes](#proposing-changes)).

| Tool | Arguments | What it returns |
|---|---|---|
| `info` | none | which view this connector gets (private notes or not) and how many notes it sees per folder |
| `search` | `query`, `scope` (default `kb`), `limit` (1-50, default 10) | the best-matching notes, project, person and topic notes first, each with matching lines |
| `get` | `ref` (name, alias, slug or path), `max_bytes` | one note: frontmatter, freshness and body |
| `related` | `name`, `hops` (1-3) | entities linked by typed relationships |
| `changes` | `since` (8h, 2d, 1w, a date such as 2026-12-01, or a commit's full 40-character sha; default 2d), `limit` (1-200) | the commits since then that touch a note it sees, newest first, each with its date and notes. At most 2000 commits are walked (`capped` says so); a subject that names a note it can't see reads "(subject withheld)" |
| `list` | `folder` (default `knowledge-base`; `''` is the top), `limit` (1-500) | a folder's notes (title, type, status, freshness) and its subfolders with note counts |
| `links` | `ref`, `limit` (1-200) | a note's `[[wikilinks]]`: the notes it links to, and the notes that link to it with the lines that do |

Each tool returns the same JSON envelope as `scoutctl query` ([query-cli.md](query-cli.md)), as text
and as structured content. "Nothing found" is an ordinary answer; a bad argument or a refusal is a tool
error. Nothing the server does writes the vault. It appends each call to the audit log
(`.scout-logs/kb-reads.jsonl`), with the calling agent's id.

## Proposing changes

An agent never writes the vault from here. A delegate's agent (listed under `privacy.delegates`) that
has an inbox clone on the server (`--inbox <agent>=<clone>`, or `SCOUT_MCP_INBOXES`) also gets four
tools. Each writes one proposal into that clone and pushes it to the delegate's inbox, exactly as
`scoutctl inbox propose` would. Scout collects them between runs, or when you run `scoutctl inbox pull`.

- **A new fact, a document, a note edit or a comment waits for you.** Nothing changes until you accept it with
  `scoutctl inbox review`.
- **Marking an item done, snoozing it, or setting its estimate or time block doesn't wait.** Scout makes the
  change itself, on today's list only and only for an item that agent can see, up to a daily limit for each
  kind: 10 done, 10 snoozed, 30 estimates, 10 blocks set and 10 cleared. Each is its own commit.
  The commit message names the agent, the item and an id, and `scoutctl inbox revert <id>` undoes that change
  if nothing has changed the item since.

| Tool | Arguments | What it proposes |
|---|---|---|
| `propose_note_edit` | `path`, `edits` (1-10 `{old, new}`), `reason` | exact replacements in one note's body; each `old` must be in the note once, as `get` shows it |
| `propose_observation` | `text`, `about`, `source` | a fact or correction in words, filed as the agent's note once you accept it |
| `propose_document` | `document`, `title`, `revision`, `text`, `url` | a copy of a whole document the agent keeps elsewhere, up to 100,000 characters, in one proposal; you accept it once, as one note |
| `propose_task_update` | `op` (mark-done, snooze, add-comment, set-estimate, set-block, clear-block), `tag`, `date`, and the op's own arguments | a change to one action item, by its `[#TAG]` in one day's file. Only `add-comment` waits for your review |

The server checks a note edit against the note before it proposes it, so an edit that couldn't apply
comes back to the agent as an error at once. Your review checks it again, against what the delegate's
mirror showed: an edit to text the mirror hasn't synced yet waits for the next sync. Only the agent the
token belongs to can propose, and only into its own inbox.

The `old` text is matched against the note as the agent is shown it: lines that name a note it can't
see are left out, and text that is only on those lines is refused. A delegate added to
`scout-config.yaml` but not yet committed gets "this note can't be shown to you as it is committed"
on every note edit: commit the config first.

A document is known by its own id there (`document`), so one document is one note:
`knowledge-base/from-agents/<agent>/document-<hash of the id>.md`. When the document changes, the agent sends it again
with a higher `revision`; accepting that replaces the note, and git keeps the earlier text. Scout refuses a
revision that isn't higher, and won't replace a note you edited by hand. The note is private, says which
revision it holds, and is shown to no connected agent, the one that sent it included. Its text may hold web
links, tables, checklists and code blocks. It may not hold wikilinks, images, HTML tags (but `<br>`), footnotes, `[#TAG]`s or
anything that reads as your own instruction to a run: such a document is refused whole, never altered, and the
error names the lines to mend. Update Scout on the computer that pulls the inbox
before an agent sends its first document: an older Scout refuses one as an unknown kind.

The push runs after the proposal is committed, without holding up other calls, and has about a
minute. When it can't finish (the inbox is unreachable, or the push ran out of time) the result says
`pushed: false` with a note: the proposal stays committed in the clone and goes out with the agent's
next proposal, or you can push the clone by hand.

### Reviewing what agents proposed

`scoutctl inbox review` lists everything that waits, grouped by what accepting it does. Take the simple ones
together and look at the rest one by one:

```bash
scoutctl inbox review accept --all --preview        # what one batch would take, and what it leaves out
scoutctl inbox review accept --all                  # shows it again, and asks for its code
scoutctl inbox review show <ULID>                   # one item's exact change
scoutctl inbox review undo --batch <id>             # puts a batch back
```

- `--delegate`, `--kind`, `--landing`, `--older-than 7d` and `--ulids` pick a smaller set. `reject --all`
  takes the same.
- A batch takes up to 50 items, at most 10 comments and 5 of one kind of task change, with one commit each.
  If anything about the set changed since you looked, nothing is accepted.
- **Some items never go in a batch:** edits to your notes, whole documents, and anything Scout wants you to see on its own, such as
  look-alike letters, hidden characters, very long text, text that claims to be verified, a duplicate, more
  than 20 proposals within an hour, or an agent whose first 10 proposals you haven't decided one at a time.
- A proposal that looks like it holds a password, key or token can't be accepted at all.
- `undo` skips whatever changed since you accepted it. `scoutctl inbox review batches` lists what you did.
- Proposals wait until you decide. To reject old ones automatically, set a limit for an agent:
  `scoutctl delegate inbox <agent> --expire-after 30d` (`--no-expiry` ends it).

## Who is asking: one token per agent

Every client gets its own token, and the token decides who is asking. A client can't claim another
name. Make one per client:

```bash
scoutctl mcp token duet
```

It prints the token, once (give it to the client), and a line such as `duet 3f9a…` (give that to the
server). The server keeps only those hash lines, in a file passed with `--tokens` or in
`SCOUT_MCP_TOKENS` (one line each, or comma-separated). An agent may have several tokens, so each
client can be cut off on its own: delete its line and restart.

A call reads as exactly what `scoutctl query --as <agent>` would show that agent:

- An agent listed under `privacy.delegates` in `scout-config.yaml` reads as `delegate:<agent>`. It
  sees private notes only with `include_private: true`.
- An agent listed with `profile: owner` is your own always-on agent (a Claude Duet session, say),
  once you trust it from your own terminal with `scoutctl delegate trust <agent>`. It then reads what
  you read, private notes and the paths `local_only_add` keeps home included (finance or other
  sensitive folders too, unless you list them under its `never:`), except machine plumbing
  (`local_only.always`), the phone inbox, notes holding someone else's shared content, and anything
  under its own `never:` globs. Without the grant it reads as a plain delegate, and the server's
  startup log says `profile: owner in config, but not trusted`. The grant is checked on every call,
  so `scoutctl delegate untrust <agent>` applies to the next one. See `docs/query-cli.md`.
- Any other agent reads as `elsewhere`: no private, local-only or shared-in note.
- The server's own `SCOUT_READER` caps every token. Serving a delegate mirror pins it to that
  delegate, so only that delegate's tokens work there; the server says so at startup.

At startup the server prints one line per agent with the view its tokens get. Read it before you
connect anything.

### Tokens, or signing in

A server for yourself has one owner and a handful of clients, so a token per client is enough, and it
can be revoked one client at a time. A client sends its token as `Authorization: Bearer <token>`. For one
that can't set a header, the server also takes the token as the last part of the URL:
`https://<host>/mcp/<token>`. Treat that URL like a password. The server never writes the path to its
log.

A server for several people can let them sign in instead, with an account they already have: see
[Let people sign in](#let-people-sign-in). It uses OAuth, and a sign-in provider you choose does the login,
the consent and the token storage. Scout only checks what the provider issued. Tokens in a header keep
working beside it; a token in the URL doesn't.

## Where to run it

The server needs the vault on the same machine, and a public HTTPS address. Two ways:

### A. Hosted, serving a delegate mirror (always on)

Scout already pushes each delegate's filtered copy of the vault to a private GitHub repository (the
delegate mirror). A small host clones that mirror, pulls it every ten minutes, and serves it. Nothing
leaves your computer that the mirror didn't already hold. The host does hold a copy of the mirror and a
token that can read it.

`plugin/engine/deploy/mcp/` has a `Dockerfile`, its `entrypoint.sh` and `fly.toml.example` for
[Fly.io](https://fly.io). A shared-cpu-1x machine with 512 MB costs about $3-4 a month if kept
running, and less if it stops when idle (the example's default; the first call after a stop waits a
few seconds while it clones the mirror again).

1. Make a GitHub fine-grained token that can only **read Contents** of the mirror repository.
2. Make the connector's token: `scoutctl mcp token duet`.
3. From `plugin/engine/deploy/mcp/`: copy `fly.toml.example` to `fly.toml`, set `app`, then

   ```bash
   fly launch --no-deploy --copy-config
   fly secrets set SCOUT_MIRROR_REPO=<owner>/<mirror> SCOUT_MIRROR_TOKEN=<github token> \
     SCOUT_MCP_TOKENS="duet <hash from step 2>"
   fly deploy
   ```

   It builds the engine from the latest release. To build another version, uncomment `SCOUT_REF` in
   `fly.toml` and set a tag or a branch.
4. `fly logs` shows `duet reads as delegate:duet, private notes included`. Check
   `https://<app>.fly.dev/healthz` answers `{"ok": true}`.

Any host that runs a container works the same way: set the three environment variables and expose
port 8080 behind HTTPS.

### Many vaults on one server: an accounts file

One server can serve several people's vaults, one per account. Each token belongs to one account and
reads only that account's vault: no tool, cache, link, symlink or proposal reaches another's. An account's
vault is always a delegate mirror clone (what `scoutctl delegate sync` pushes), read as the delegate its
manifest names, so a server never shows an account more than its owner's Scout pushed, whatever the
server's own `SCOUT_READER` is. Give
`scoutctl mcp serve --accounts <file>` (or `SCOUT_MCP_ACCOUNTS=<file>`) instead of `--tokens`, `--inbox`
and `--repo`:

```yaml
schema_version: 1
accounts:
  - id: alex                        # lower-case letters, digits and hyphens
    vault: /srv/vaults/alex         # absolute: a clone of delegate:duet's mirror; vaults may not nest
    inboxes:                        # optional: the delegate's inbox clone, so it may propose
      duet: /srv/inboxes/alex-duet
    tokens:                         # each one the mirror's delegate's (one per client)
      - agent: duet
        sha256: <hash from `scoutctl mcp token duet`>
        expires: 2027-03-01T00:00:00Z   # optional
      - agent: duet
        sha256: <hash>
        revoked: true                   # optional
```

The server re-reads the file whenever it changes, so removing or revoking a token applies to the next
request without a restart, and an expired token stops working at its time. A file that no longer loads
refuses every request (503) until it does, rather than keep serving tokens you meant to revoke: write it
to a temporary file and rename it over the old one, and check it first with
`scoutctl mcp check-accounts <file>`, which also says what each token reads. The server also tries a file
that doesn't load again every ten seconds. An unknown, expired or
revoked token gets the same 401; the server's log names the account of an expired or revoked one. Each
call is audited in its own account's vault, and the server's log names it `account/agent`.

The file is the server's configuration: it must belong to the user the server runs as (or root), and
neither it nor its folder may be writable by anyone else, or the server refuses it (`check-accounts` warns).
Design: `docs/superpowers/specs/2026-12-17-mcp-vault-per-account-design.md`.

**What a hosted clone needs.** An account's vault is a git clone that its owner's pushes fill, so the server
doesn't trust what a push may bring:

- **It is a clone of its own**, with a `.git` folder, of a delegate mirror (above).
- **Git checks out no links in it.** Make it with `core.symlinks=false`, so a symlink someone committed arrives
  as a small text file:

  ```bash
  git clone -c core.symlinks=false https://github.com/<owner>/<mirror>.git /srv/vaults/alex
  ```

  The server refuses an accounts file that lists a clone without the setting, and so does `check-accounts`. For a
  clone you already have, run `git config core.symlinks false` in it. That doesn't change a link that is
  already there: delete each one that `find . -name .git -prune -o -type l -print` shows, then run
  `git reset --hard`, or clone again.
- **Its `.scout-logs`, `.scout-cache` and `.scout-state` are plain folders**, or not there yet: the server keeps its
  logs and caches in them. While one is anything else or holds a link, the account's token gets a 503, and the log
  says why, once. The server also opens those folders without following links each time it writes, so one
  swapped for a link after the check is not written through.

None of this applies to a server with one vault (`--tokens` and `--repo`), whose owner may keep those folders
behind links.

### Let people sign in

With a `sign_in` block in the accounts file, a person adds the server's plain URL, `https://<host>/mcp`,
to Claude, signs in with your provider, and reads only their own account's vault. Without the block
nothing changes. It needs a hosted OAuth provider that supports MCP clients (WorkOS AuthKit, for
example) and the engine's `sign-in` extra:

```bash
pip install "scout-engine[sign-in] @ git+https://github.com/Raven-Scout/Scout@stable#subdirectory=plugin/engine"
```

```yaml
schema_version: 1
sign_in:
  issuer: https://example-beta.authkit.app            # exactly the provider's `issuer`
  resource: https://scout.example.com/mcp             # this server's URL, exactly as people enter it
  jwks_uri: https://example-beta.authkit.app/oauth2/jwks
  algorithms: [RS256]                                 # optional: this is the default
  name: My Scout                                      # optional: what clients call the server
accounts:
  - id: alex
    vault: /srv/vaults/alex
    people:
      - issuer: https://example-beta.authkit.app
        subject: user_01EXAMPLE                       # the provider's id for this person
        # revoked: true                               # cuts them off, and keeps who it was
```

`issuer` and `jwks_uri` are in the provider's
`https://<provider>/.well-known/oauth-authorization-server`. In the provider, register `resource` as a
resource indicator (its access tokens must carry it as their audience), leave on only the login method you
mean (GitHub, say), and close sign-up to everyone you haven't invited. If a proxy sits in front of the
server, let `/.well-known/oauth-protected-resource` and everything under it through.

**Linking someone.** A person is known by the provider's `issuer` and their `subject` there, never by email
address or username, and nobody can claim an account themselves:

1. Add their account, with no `people`, and invite them in the provider.
2. They add the connector and sign in. The server refuses them, tells them their sign-in id, and logs once
   `sign-in refused: subject user_01… isn't linked to an account`.
3. Find that id among the provider's users, and confirm with the person, somewhere you already talk to
   them, that it is their login. An invitation can be forwarded: never link an id only because it turned up.
4. Add it to the account, run `scoutctl mcp check-accounts <file>`, and rename the file into place. They
   connect again.

**Removing someone.** Set `revoked: true` on their row rather than deleting it: `check-accounts` then still
says whose tag in the logs is theirs. It applies to their next request, even though their access token hasn't
expired. Then delete their authorization in the provider, so their client stops refreshing.

Someone signed in but not linked gets a 403 that says nothing about which accounts exist.

A person reads what the account's tokens read: the mirror, as its delegate. They may propose changes when
the account has an inbox. There are no separate OAuth scopes for that.

The server fetches the provider's keys from `jwks_uri` when it first needs them, every 15 minutes while
in use, and when a token names a new one, at most once every 30 seconds; a token naming a key it
can't ask about yet gets a 503. If it can't fetch them, it uses the ones it has for up to an hour, then
answers sign-ins with a 503. A provider that publishes an empty key set has withdrawn its keys: nobody can
sign in until it publishes one. The server's log says why access tokens are refused, once per reason every
ten minutes, and never holds a token.

Several people may share an account. They see the same notes, and the audit log and the server's log tell
them apart by `person`, a short hash; `scoutctl mcp check-accounts <file>` prints whose each one is. Design:
`docs/superpowers/specs/2026-12-22-hosted-sign-in-design.md`.

### B. On your Mac, through Tailscale Funnel (no copy is stored elsewhere)

The server reads the full vault on your Mac, and [Tailscale Funnel](https://tailscale.com/kb/1223/funnel)
gives it a public HTTPS address. Each token gets its own view. The connector works only while the Mac is
awake and online.

`plugin/engine/deploy/mcp/mac-setup.sh` does the setup. It installs the engine into its own venv under
`~/.scout-mcp` (the `scoutctl` your scheduled runs use stays as it is), makes a token, and installs a
launchd job (`com.raven-scout.mcp`) that runs the server on `127.0.0.1:8765` and restarts it if it stops.
It needs [uv](https://docs.astral.sh/uv/).

1. Run it (`duet` is the agent; `SCOUT_REF=stable` installs the latest release).
   To let the agent propose changes, link its inbox and make its key first, with the `scoutctl` your
   scheduled runs use, and add `SCOUT_MCP_INBOX=<owner>/<repo>` to the command below:

   ```bash
   scoutctl delegate inbox duet --create-repo <owner>/<repo>   # once: a private repo for its proposals
   scoutctl delegate key duet --inbox                          # the key that pushes to it
   ```

   Then:

   ```bash
   curl -fsSLo /tmp/scout-mcp-setup.sh \
     https://raw.githubusercontent.com/Raven-Scout/Scout/stable/plugin/engine/deploy/mcp/mac-setup.sh
   SCOUT_REF=stable sh /tmp/scout-mcp-setup.sh duet
   ```

   It prints what each token sees (check `duet reads as delegate:duet, private notes included`) and
   the token, once.
2. Install Tailscale from [tailscale.com/download](https://tailscale.com/download) and sign in. To use
   its command line, turn it on in the app's settings, or use
   `/Applications/Tailscale.app/Contents/MacOS/Tailscale` in place of `tailscale`.
3. Publish the port. The first time, Tailscale prints a link to allow Funnel on your tailnet: open it,
   allow it, and run the command again.

   ```bash
   tailscale funnel --bg 8765
   tailscale funnel status
   ```

   `status` shows the address, `https://<mac-name>.<tailnet>.ts.net`. The connector URL is that plus
   `/mcp/<token>`. Check `https://<mac-name>.<tailnet>.ts.net/healthz` answers `{"ok": true}`.

Running it again updates the engine and keeps the token and the inbox clone. Other tasks:

- **Proposals:** `~/.scout-mcp/venv/bin/scoutctl inbox pull`, then `inbox review`. That engine knows
  every kind of proposal the server makes, even before your scheduled runs' engine is updated.

- **Log:** `~/.scout-mcp/serve.log`.
- **Engine version:** at startup the server logs whether its engine is the one the vault was last
  upgraded with (`plugin.version_at_last_update` in `scout-config.yaml`). It records what it found in
  `~/.local/state/scout/mcp-server-<port>.json`, and `scoutctl bootstrap doctor` warns while a running
  server's engine isn't the vault's. To fix that, run the script again with `SCOUT_REF=v<the vault's
  version>`, or upgrade the vault when the server is the newer one.
- **What is running:** `scoutctl mcp status` lists each server running on this Mac with its port, vault
  and engine version, and whether that is the vault's engine now. `--json` prints the same for a program:
  `servers`, each with an `engine_check` of `match`, `mismatch` (`fix` says what to do) or `unknown`
  (`reason` says why), and `notes` on status files it couldn't read. It reads the files above, so it
  never sees a token. It skips a file whose process is gone. A server started with `--accounts` writes no
  such file and isn't listed.
- **Stop it for now:** `launchctl bootout gui/$(id -u)/com.raven-scout.mcp`. Start it again by running
  the script again.
- **Remove it:** `sh /tmp/scout-mcp-setup.sh --uninstall`, then `tailscale funnel --https=443 off`.
- **Revoke a token:** delete its line from `~/.scout-mcp/tokens`, then run the script again.

## Add it to Claude

1. In Claude, open **Settings > Connectors > Add custom connector**.
2. Name it Scout. For the URL, paste `https://<host>/mcp/<token>`. Leave the OAuth fields empty. (If the
   server lets people sign in, the URL is `https://<host>/mcp`, and Claude opens the sign-in page.)
3. In a chat, turn the Scout connector on and ask something like "What does Scout say about
   Priya?"

Claude Code and other clients that can send headers use the plain URL and the header:

```bash
claude mcp add --transport http scout https://<host>/mcp --header "Authorization: Bearer <token>"
```

## Details

- Transport: streamable HTTP, stateless, JSON responses only. `POST /mcp` carries JSON-RPC; `GET` is
  405 (no event stream). Protocol versions 2024-11-05 to 2025-11-25.
- A request with a browser `Origin` header is refused unless that origin is allowed. `https://claude.ai`
  and `https://claude.com` always are; add more with `--allow-origin`. A request without one, which is
  what a connector's backend sends, is checked by token alone.
- `GET /healthz` needs no token and says only `{"ok": true}`. With `sign_in`,
  `GET /.well-known/oauth-protected-resource/mcp` needs none either and names the provider.
- Reads run side by side, four at a time; proposals take turns. Bodies over 1 MB are refused.
- A call still running after 40 seconds gets a tool error telling the client to ask again. The call keeps
  running, and its answer goes to the same call from the same agent if it comes within five minutes. The
  same call asked twice at once runs once. A call that never got a worker in time is refused as busy and
  isn't run.
- `search` stops after 20 seconds with the best matches it has so far, marked `partial: true`, with
  `searched_notes` out of `notes_in_scope`. It reads project, person and topic notes first and the daily
  `action-items/` lists last.
- The server keeps the vault's list of notes between searches, so a computer that is slow to list the vault can
  still search it. Each search asks for a new list, and waits up to 2 seconds for it when there is an earlier one
  (from the last hour) to use instead. `listing_age_s` in the answer says how many seconds old the list is: a note
  added since isn't found, and every note returned is read and labelled again first. Only the owner's own agent
  (`profile: owner`, trusted) is answered this way; for any other agent each search lists the vault itself.
- The owner's own agent is answered from a word index, which Scout makes and keeps up during searches: there is
  nothing to set up. The first search after an upgrade has every note to index, so on a slow computer it may answer
  `partial: true`; the server goes on by itself and later searches read only the notes that changed. The index is one
  file per vault and agent in `~/.local/state/scout/scout-note-index/`, readable by the owner alone. It holds the
  words of the notes that agent may see (which note, which position, not the text) and those notes' paths, titles,
  aliases and first headings. Words edited out of a note can stay in the file for a while. Deleting it is always safe.
  Any other agent's search reads the notes in its scope, as does every search when Python's SQLite is older than 3.43.
- A search that reads the notes uses `rg` (ripgrep) when it is on the server's PATH and reads files in Python
  otherwise, which is much slower on a large vault. The server says at startup when `rg` is missing.
- The server's log has one line per call: tool, agent, a few safe arguments (scope, limit), outcome, and
  where the time went, for example
  `call search duet scope=all limit=10: ok in 2140ms (labels 1650ms, grep 410ms, read 30ms; files=3204 reread=3204 index=other-engine:0.18.26 grep=rg searched=3204; results=10)`.
  With the word index the line has `words=index indexed=3` instead of `grep`: `indexed` is how many notes were read
  again. The server also logs `indexed 1200 notes in …` when it has gone on by itself.
  `reread` near `files` means the privacy index was thrown away; `index` says why (`missing`,
  `other-engine:<version>` when scheduled runs and the server are different engine versions, `other-policy`
  after a privacy change). It never logs the words searched for or a note's path. A search from the kept list
  says `listing=new` or `listing=kept` instead, and the listing has its own line:
  `listed the vault in 1650ms (labels 1650ms; files=3204 reread=3204 index=missing)`.
- Revoke a client by deleting its line from the tokens and restarting (`fly secrets set` restarts on
  Fly).
