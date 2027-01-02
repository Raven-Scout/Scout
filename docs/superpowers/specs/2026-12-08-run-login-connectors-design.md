# Scheduled runs: sign in reliably AND keep the claude.ai connectors — design

Status: **approach A chosen by the maintainer (2026-12-08); partly built.** The health findings (§7),
the app's "Sign in to Claude again" (§8) and a stopgap refresh before each run (§6.2, R3) have
shipped. The sign-in decision itself (`scoutctl auth prepare-run`, §6.1, §6.4, §6.5) and the Phase 0
measurements (§9) have not. §1.1 is the list, checked against `main` on 2026-12-22. The maintainer
also ruled that upgrades switch automatically (§6.5), runs are pinned to one organization (§6.5), and
Phase 0 runs on the maintainer's login in a cleared window (§9). Calls the spec author made are marked
as such.
Builds on: #267 and run-health P6 (`scoutctl auth setup-token`), #894 / #901 / #905 (Sign in with
Claude), the run write sandbox (`2026-11-15-run-write-sandbox-design.md`), connector health
(`connector_health_report.py`).
Related, not replaced: `2026-10-29-connected-accounts-oauth-design.md` (Scout's own Linear and Slack
sign-in for the engine's pre-fetch).

## 1. Why

Scout's scheduled runs need two things at once:

1. **a sign-in that works unattended**, night after night, inside the run sandbox; and
2. **the user's claude.ai connectors** (Slack, Linear, Granola, Gmail, Google Calendar, Google Drive,
   …), which most phases read.

Since #894 made the long-lived `claude setup-token` token the runs' sign-in, runs have (1) and not
(2). On one vault, measured from the runs' transcripts (headless runs, `entrypoint: sdk-cli`,
counting the `deferred_tools_delta` attachment's `mcp__claude_ai_*` names):

- every headless run up to the switch was offered 334 connector tools from 13 claude.ai connectors;
- every run since was offered **0**; only locally configured MCP servers remain;
- the connector call log agrees: no `mcp:claude_ai_*` call after the switch. The app's health banner
  reads "Granola isn't working (+5 more)".

The connectors the runs actually called in the week before the switch: Slack (most, by far), Linear,
Granola, Gmail, Google Calendar, Google Drive.

The token was adopted because the interactive login failed runs. On the same vault, 18 runs failed
`auth_race` and 2 `oauth_expired` in the seven days before the switch, against almost none before
that.

### 1.1 What has shipped, and what hasn't

Checked against `main` on 2026-12-22.

| Piece | State | Where |
|---|---|---|
| The ledger's `sign_in`, `claude_ai_tools` and `claude_ai_servers`; `connectors.unavailable`, `connectors.off_by_token`; one finding in place of the per-connector alerts (§7) | Shipped (#917) | `scout/claude_ai_offer.py`, `scout/health.py`, `run-outcome.sh.tmpl` |
| `auth.login_ending`: yellow 5 days ahead, red on the day (§7) | Shipped (#917, #956) | `scout/health.py` |
| `scoutctl auth login`, the `login` block in `auth status --json`, the login record, "Sign in to Claude again", the app's notice before the login ends (§8) | Shipped (#956) | `scout/claude_login.py`, `scout/claude_auth.py`, the app |
| R3, the refresh by one small model call before a run (§6.2) | Shipped as a stopgap, on by default (#952); it now runs before the pre-session hooks (#1076) | `scout/run_login_refresh.py`, `scout/run_start.py` |
| `scoutctl auth prepare-run` (§6.1) and the wrapper acting on its answer (§6.4) | Not built | |
| Falling back to the stored token when the login fails (§6.4) | Not built: a stored token is used whenever there is one, and the login only when there is none | `claude-with-retry.sh.tmpl` |
| `scoutctl auth runs login\|token\|status`, the organization pin, `auth.account_changed`, the switch on upgrade (§6.5) | Not built | |
| R1 or R2, a refresh without a model call or from inside the sandbox (§6.2, §6.3) | Not built; waits for Phase 0 | |
| Phase 0 (§9) | No results recorded | |

What that means until the rest is built:

- An install with no stored token runs on the login and gets connectors. When the login ends, every
  run fails until someone signs in again: there is no fallback.
- An install with a stored token runs on the token, whatever the login's state, and gets no
  claude.ai connectors.
- A run that starts with a fresh access token but outlives it can still fail partway (§6.2).

The login has a fixed end date that using Claude Code doesn't move (§2.1), so an install without a
token needs a person to sign in again before each one. `auth.login_ending` and the app's notice are
what say so today.

## 2. What we know

### 2.1 Documented (Claude Code docs, read 2026-12-08)

- **A setup-token token never loads claude.ai connectors.** The authentication page says the token
  "can't establish Remote Control sessions or fetch claude.ai connectors"; locally configured MCP
  servers still work. The MCP page says connectors are fetched only when the active authentication
  is a claude.ai subscription login. The same holds for an API key, `apiKeyHelper`, a third-party
  provider or a Console login. No setting turns them on for a token
  (`ENABLE_CLAUDEAI_MCP_SERVERS` and `disableClaudeAiConnectors` only turn them *off*).
- **The token outranks the login.** In the documented precedence `CLAUDE_CODE_OAUTH_TOKEN` comes
  before the stored subscription login, so a process with the variable set never uses the login,
  and gets no connectors.
- **The interactive login has a fixed end date.** `claude auth status --json` reports `authMethod`
  (`claude.ai` for the login, `oauth_token` for a token) and `loginExpiresAt`; the docs say using
  Claude Code doesn't extend it, and the user signs in again in the browser
  (`claude auth login`). The
  organization or plan sets the length. `claude auth status` makes no model call.
- **There is no documented refresh-only command.** `claude auth` has `login`, `logout` and `status`.
- **Refreshes share one lock.** The errors page documents "another Claude Code process is
  refreshing" (the "shared refresh lock") and says signing in again doesn't wait on it.
- **The Anthropic-hosted Google connectors can't sign in locally.** The MCP page says Gmail, Google
  Calendar (and Microsoft 365) "don't support local OAuth from Claude Code"; they come from claude.ai
  only.
- **A headless run can't complete an MCP server's OAuth.** `-p` has no `/mcp` panel; the sign-in is
  done once interactively (`/mcp` or `claude mcp login <name>`) and the run reuses it.

### 2.2 Measured (CLI 2.1.337, no model spend)

- The CLI keeps its refresh lock as a file in its config folder (the string `.oauth_refresh.lock`)
  and saves the refreshed login to the login Keychain. Among its error strings: "Could not refresh
  your login: can't save to the Keychain · … · In a sandbox, run claude outside it".
- The run write sandbox denies every write under `~/.claude` except the listed carve-outs
  (`CLAUDE_HOME_CARVE_DIRS`: `projects`, `sessions`, …). The lock file isn't among them.
- The failed runs' logs show the org-settings handshake giving up on both attempts, 60 s apart:
  "couldn't verify your sign-in with Anthropic yet (its sign-in token was still being refreshed,
  often by another Claude Code process)". A real race clears in seconds, but this didn't.
- The sandbox had been enforced since mid-November, but the failures start at the beginning of
  December. **Working hypothesis:** a run inside the sandbox can never refresh the login itself. It
  only worked while an unsandboxed process (an open session, the desktop app) had refreshed
  recently enough. Something (a CLI update that checks the credential at start, fewer
  open sessions, or both) ended that. Phase 0 confirms or refutes it (§9).
- The Keychain item's attributes (`security find-generic-password -s "Claude Code-credentials"`
  without `-w`/`-g`) show its modification time without reading the secret. That is how Phase 0
  watches refreshes.

### 2.3 Remote MCP servers the user's connectors could come from (approach B's survey)

| Connector | Public remote MCP | Works with Claude Code's own OAuth |
|---|---|---|
| Linear | `mcp.linear.app/mcp` | Yes (dynamic client registration) |
| Granola | `mcp.granola.ai/mcp` | Yes (reported working; Granola's docs give the `claude mcp add` line) |
| Slack | `mcp.slack.com` | No dynamic registration: needs a registered Slack app's client ID **and secret** |
| Gmail, Calendar, Drive | Google's Workspace MCP servers | Need the user's own Google Cloud project, consent screen and OAuth client. The claude.ai ones can't sign in locally |

## 3. Constraints

- **No paid API and no hosted service.** Runs use the maintainer's own Claude login; Scout is
  low-budget OSS.
- **No secret ships** in the app or the engine (a public binary's secret isn't secret).
- **Setup for a non-technical user** is a button and a browser page, never a terminal.
- **The run sandbox and the KB gates stay whole.** Any carve-out is a literal path, justified, and
  modelled in `profile.decide` and the replay like every other rule.
- **No token value is ever printed, logged or returned**, by Scout or by tests. The login is read
  only through `claude auth status` and Keychain *attributes*.
- **A run must never fail because the login lapsed** if the token is there. Losing connectors is
  degraded, but losing the run is an outage.

## 4. Approaches

| | A. Login for runs, refreshed outside the sandbox, token fallback | B. Scout-owned remote MCP servers under the token | C. A plus B for Linear and Granola |
|---|---|---|---|
| Connectors restored | All the user has in claude.ai | Linear, Granola; Slack only with a Scout Slack app and its secret; Google effectively never | All, plus two that survive a lapsed login |
| Reliability | Runs never fail on the login (token fallback); connectors drop only when the login lapses or a refresh fails, and health says so | Token sign-in as today; each server's OAuth can lapse separately | As A |
| Setup for the user | One browser sign-in every few weeks (the login's end date), prompted ahead of time | A sign-in per service; Google needs a Cloud project (not feasible for a non-technical user) | Both |
| Security | No new secret; at most one literal lock-file carve-out (§6.3) | Per-server OAuth tokens in Claude Code's store; new network destinations; Slack needs a shipped secret (ruled out by §3) | Both |
| Cost | None | None, unless Google verification is needed for restricted Gmail scopes (a security assessment) | As A |
| Effort | Small to medium | Large, and blocked for Slack and Google | Large |

**Chosen: A** (maintainer, 2026-12-08). B restores about a fifth of the calls the runs make and can't
reach Slack or Google within §3. C doubles the sign-in surface for two connectors A already covers
while the login is valid. A connector health finding (§7) is part of A either way.

## 5. Design overview

This is the target. Today the box marked NEW is `scoutctl run-start prepare`, which the runners call
after their gates and before the pre-session hooks: it refreshes the login (R3) but doesn't choose
between the login and the token. `prepare-run` belongs in that same place (`run_start.sign_in_check`),
so that a run whose sign-in is hopeless is known before the hooks. The wrapper keeps its own call only
for a runner or an engine that didn't make the check.

```
launchd → run-*.sh → claude-with-retry.sh (unsandboxed)
                       │
                       ├─ scoutctl auth prepare-run --json   ← NEW (unsandboxed, no model)
                       │     claude auth status (token unset) → login valid long enough?
                       │     refresh if needed (§6.2) → verify
                       │     → {"use": "login"} or {"use": "token", "reason": …}
                       │
                       ├─ use=login → leave CLAUDE_CODE_OAUTH_TOKEN unset → connectors load
                       ├─ use=token → export the stored token as today → runs, no connectors
                       │
                       └─ sandbox-exec … claude -p …   (attempt loop unchanged)
```

The decision is made once per run, before the first attempt, outside the sandbox, by the engine. The
wrapper only acts on it.

## 6. The sign-in decision

### 6.1 `scoutctl auth prepare-run`

*Not built.* New subcommand on the existing `auth` group. Runs unsandboxed, from the sign-in check in
`scout/run_start.py` (§5), with a hard timeout (default 30 s; on timeout the answer is `token`, reason `status_timeout`).

1. If `CLAUDE_CODE_OAUTH_TOKEN` is already in the wrapper's environment (the user set it), answer
   `{"use": "environment"}` and do nothing else: today's "environment wins" rule stands.
2. Run `claude auth status --json` with `CLAUDE_CODE_OAUTH_TOKEN` removed from its environment, so it
   reports the stored login, not the token. Read only `loggedIn`, `authMethod`, `loginExpiresAt`.
3. Use the login when all hold:
   - `loggedIn` and `authMethod == "claude.ai"`;
   - `loginExpiresAt` is later than now plus the run's longest possible duration (the slot's run
     timeout from the awake-time limit, else a 4 h default). A run must not outlive its login;
   - the refresh step (§6.2) succeeded or wasn't needed;
   - the owner hasn't turned the login off for runs (`scoutctl auth runs token`, §6.5).
4. Otherwise answer `token` with one reason: `no_login`, `login_expired`, `login_ending`
   (inside the margin), `refresh_failed`, `status_failed`, `status_timeout`, `pinned_token`,
   `account_changed` (§6.5).
   With no stored token either, answer `login` anyway (today's behaviour: the run tries, and fails
   `oauth_expired` if it must).
5. Output, versioned (`schema_version: 1`), never holding a secret:

```json
{"schema_version": 1, "use": "login", "reason": null,
 "login": {"method": "claude.ai", "ends_at": "2027-01-05T12:00:00Z", "refreshed": true},
 "token": {"stored": true, "source": "keychain"}}
```

Its output becomes a contract fixture (`plugin/engine/tests/fixtures/contract/run-sign-in.json`,
generated with `SCOUT_REGEN_CONTRACT=1`) only once the app reads it (§8). Until then the app reads
`.claude-sign-in.json`.

### 6.2 Refreshing outside the sandbox

*R3 shipped first, as a stopgap (#952): `scoutctl auth refresh-login`, one `claude -p` call to the
cheapest model with no tools, MCP servers or user settings, before every claude-code run on the login.
It is on by default (`SCOUT_PRERUN_REFRESH=0` turns it off), at the maintainer's request, although the
text below has it off. It renews only an access token the CLI considers due, so it doesn't cover a run
longer than the token it starts with. `scoutctl auth keep-login` does (#893): it renews the login beside
the run, by R1 (§9, "Measured on Linux"). R1 could replace R3 before the run too, but a refused login
would then no longer be noticed there. A Mac that slept past the token's end can still lose that race: the
run's next request goes out before the renewal lands, or the token refreshed before the run ended before the
session began. So a sandboxed run on the login that fails with "OAuth access token has expired" (verdict
`login_expired`) is refreshed once outside the sandbox and tried again, or resumed from its commits, like a
sign-in race. Only a refresh that Claude rejects, or a second expiry, tells the owner to sign in.*

The access token inside the login is short-lived and is refreshed by whichever Claude Code process
needs it first. A run inside the sandbox can't refresh it (§2.2), so a run must start with an access
token that will last the whole run, **or** be allowed to refresh. Phase 0 (§9) picks one of these by
measurement, in this order of preference:

- **R1: a non-model command refreshes a stale login.** Phase 0 tests whether
  `claude auth status` or `claude mcp list` refreshes an access token that is expired or nearly so
  (watched through the Keychain item's modification time). If one does, `prepare-run` runs it. That
  covers every run shorter than the access token's lifetime, which Phase 0 also measures from the
  refresh cadence. A run longer than that needs R2 as well.
- **R2: let the run refresh, narrowly** (§6.3). Needed if R1 doesn't exist, or for runs that outlive
  an access token.
- **R3: a forced refresh by a minimal model call** (`claude -p` with the cheapest model, no tools,
  no MCP, as `verify_token` does today). Only if R1 and R2 both fail. It uses subscription quota on
  every run, so it stays off unless the owner turns it on.

`prepare-run` takes the CLI's own refresh lock path into account only by calling the CLI. It never
touches the lock file or the Keychain item itself.

### 6.3 R2: the sandbox carve-out

If Phase 0 shows R2 is needed:

- Add exactly what the CLI writes to refresh. Expected: the literal lock file(s) at the root of the
  Claude config folder (`.oauth_refresh.lock`, and its `$CLAUDE_CONFIG_DIR` twin), and whatever the
  Keychain write needs from inside the sandbox. Phase 0 lists them from the kernel's deny log, not
  from guesses. No directory is opened, and nothing under `~/.claude` beyond the named files.
- Model them in `profile.decide`, add a kernel test, and run the replay over the last 50 scheduled
  runs, as for every carve-out.
- **Risk to accept.** What R2 adds is that a run could **replace** the stored login with
  another account's. Mitigation: the integrity check after each run compares `claude auth status`'s
  `orgId` and a hash of the account before and after the run. A change is a red finding, and the
  next run uses the token until the owner looks.
- The KB gates are unaffected: the lock and the Keychain aren't vault paths.

### 6.4 The wrapper

*Not built. The ledger already reads `login_fallback_reason` (as `sign_in_reason`), but nothing writes
it. Which failures count as a sign-in failure, and which are worth a retry at all, is #937's shared
classifier; this section should use its classes, not patterns of its own.*

`claude-with-retry.sh.tmpl`'s headless-login block (#267) changes from "export the stored token
whenever there is one" to "export it only when `prepare-run` says `token`". If `prepare-run` itself
is missing or fails (an old engine, a crash), the wrapper does today's thing and exports the token, so
the run happens. `.claude-sign-in.json` gains `"login_fallback_reason"` and `"connectors_expected"`
(true for `login`). `AUTH_FIX` and the desktop alert follow the decision: a rejected login says
"Sign in to Claude again", a rejected token says "Sign in with Claude" as today.

**One token attempt after a login failure** *(spec author's call, after the builder check)*. Under
`use=login`, an attempt that ends on any sign-in failure (`auth_race`, or a line matching
`AUTH_PATTERNS`: not logged in, expired, 401/403) gets exactly one more attempt on the stored token,
logged as `=== Claude sign-in: login failed (<class>), retrying once on the long-lived token ===`.
That attempt happens even when `SCOUT_RETRY_DISABLE=1` or `SCOUT_RETRY_MAX=1`, because it keeps
§3's promise, and it doesn't count against `SCOUT_RETRY_MAX`. It does go through
`budget record-attempt` like any attempt, so a login that lapses mid-run and re-runs the session is
capped by the run's budget. Without a stored token, auth failures stay fatal as today. The ledger
row's `sign_in` is the one the last attempt used.

### 6.5 Owner switch

*Not built.*

`scoutctl auth runs login|token|status` (default `login`): `token` pins runs to the token as today, for an
owner who prefers no connectors to periodic sign-ins.

**Upgrades switch automatically** *(decided by the maintainer, 2026-12-08)*. The default applies
to existing installs too: after `/scout-update`, an install that stored a token goes back to the
login with no action, and the token becomes the fallback. Its changelog `upgrade-notes` fragment
says so, along with how to stay on the token (`scoutctl auth runs token`, or the switch in
Settings). The token fallback (§6.4) means an install whose login is broken loses only its connectors,
not its runs.

**Runs are pinned to one organization** *(decided by the maintainer, 2026-12-08)*. The first time
`prepare-run` chooses the login, it records the login's `orgId` (from `claude auth status`, no model
call) in the switch's file. Later, a login on a different organization makes `prepare-run` answer
`token` with reason `account_changed`, and health raises `auth.account_changed` (yellow): "Your
Claude login is now a different organization from the one runs use". `scoutctl auth runs login`
(or the app's "Use this account for runs") re-pins to the current login. "Sign in to Claude again"
can only detect an organization change after the browser step, by comparing `orgId` before and
after. It pre-fills the current email, so a switch is unlikely, and it reports `account_changed`
when one happens. R2's integrity check (§6.3) compares against the pin.
Which account the stored token belongs to stays unknown, since checking would take a model call. Stored as an owner store in
`~/.local/state/scout/` and added to `OWNER_STATE_NAMES` in `kb/hook_paths.py`, so both sandbox
layers protect it and a run can't flip it *(builder's call: `~/.config/scout/`, where the token's
meta file is, isn't protected).*

## 7. Health: make a lost connector set loud

*Shipped in #917, except `auth.account_changed` (§6.5).*

This regression went unnoticed for a day, and the banner blamed one connector. New, whatever sign-in
is used:

- **The run ledger records how the run signed in** (`sign_in: login|token|environment`,
  `sign_in_reason`) and **how many claude.ai connector tools it was offered**
  (`claude_ai_tools`, with `claude_ai_servers` beside it; counted from the run's transcript by its Stop
  hook, names never stored).
- **`connectors.unavailable`** (red), when the newest completed run signed in with the login and
  was offered 0, on an install that has claude.ai connectors. **`connectors.off_by_token`** (yellow), when runs fall back to the token. Its fix is
  "Sign in to Claude again so runs get your connectors" and names the end date. The per-connector
  "isn't working" alerts are suppressed while either holds, so one cause gives one message.
- **`auth.login_ending`** (yellow, 5 days ahead; red on the day): "Your Claude sign-in for runs ends
  on <date>". It reads one no-secret owner record, `~/.local/state/scout/scout-claude-login.json`
  (`{schema_version, checked_at, method, ends_at, source}`, listed in `OWNER_STATE_NAMES`). One
  engine writer writes it, called by `scoutctl auth status` and `scoutctl auth login` today, and by
  `prepare-run` once it exists. Health never runs the CLI itself. Until `prepare-run` writes the record
  too, it is only as fresh as the last time the app or the owner ran one of those commands, and an
  install where neither has happened gets no warning.

**Who builds what (agreed through the coordinator, 2026-12-08).** Three pieces of work, so nothing is
built twice:

| Work | Builds | State |
|---|---|---|
| "Name the token-drops-connectors cause" | §7: the ledger's `sign_in` / `claude_ai_tools` fields, `connectors.unavailable`, `connectors.off_by_token`, suppressing the per-connector alerts, and `auth.login_ending` (reading the login record below) | Shipped (#917) |
| "Sign back in to Claude" | `scoutctl auth login` (`claude_login.py`), the `login` block in `auth status --json`, the login record `~/.local/state/scout/scout-claude-login.json` and its one writer (`claude_auth.record_login_state`), and the app wiring in §8 | Shipped (#956) |
| This spec's P1 | `prepare-run`, the wrapper decision (§6.4), the `auth runs` switch and organization pin (§6.5), the refresh R1–R3 (§6.2–6.3), Phase 0 (§9). `prepare-run` calls the same record writer with `source: "prepare-run"` | R3 shipped as a stopgap (#952); the rest is not built, and waits for Phase 0 |

This spec keeps the text of §7 and §8. Changes to them go through it.
- These are run-health findings, so `scoutctl health`, the app's banner and the notifier pick them up
  through the existing paths. The run-ledger and doctor fixtures are regenerated, never hand-edited.

## 8. The app

*Shipped in #956, except what depends on `prepare-run`: the reason runs are on the token, and its
contract fixture. The design of what shipped is `2026-12-08-sign-in-to-claude-again-design.md`.*

- Settings shows two rows: **Your Claude login** (when it ends, and "Sign in to Claude again") and
  **Fallback sign-in for scheduled runs** (the long-lived token, #894). The first says which of the two
  runs use. Once `prepare-run` exists it also says why.
- While runs use the login, the app posts one notice a day from 5 days before the login ends.
- **"Sign in to Claude again"** starts `claude auth login` the way #894 starts `claude setup-token`
  (engine-owned PTY, browser opens, nothing secret crosses to the app), as
  `scoutctl auth login --json` with the same event schema (`scout/claude_login.py`, which pre-fills
  `--email` with the current login's address). It is the default action. The token flow moves to
  Settings as "Set up the fallback sign-in" (the maintainer's pick). The app re-reads
  `auth status` on launch, on wake and every 6 h.
- **Before P1 lands**, a successful sign-in does **not** remove a stored token. Runs with a token
  stored keep using it (the token outranks the login, §2.1), and the sheet says so: "runs still use
  the fallback token until …". Only `prepare-run` (P1) moves runs to the login. It shows when
  `auth.login_ending`, `connectors.off_by_token` or `connectors.unavailable` is raised, and always in
  Settings.
- "Sign in with Claude" (the token) stays, renamed "Set up the fallback sign-in". First-run setup
  offers both, login first.
- The app reads `prepare-run`'s output through a generated contract fixture added with the first
  client change (root `CLAUDE.md` rules).

## 9. Phase 0: measure before building (no model spend, no live-auth changes)

*Not run on a Mac yet. R3 went out ahead of it as a stopgap.*

**Measured on Linux** (2026-12-31, CLI 2.1.358, a made-up login, a stand-in server, `~/.claude` read-only for
the run as in the sandbox):

- A run whose access token ends partway gets a 401 on its next request, exits 1 and says "Failed to
  authenticate. API Error: 401 OAuth token has expired". It sends no refresh.
- The same run goes on when another process renews the stored login first: the CLI reads it again.
- R1 exists. With 300 seconds or fewer left, `claude plugin list` and `claude mcp list` renew the login with
  no model call, and with more left they don't. `claude auth status` renews it only while the account's
  profile isn't cached yet, so it can't be relied on.
- Still open for a Mac: the same with the login in the Keychain, and how long an access token lasts.

All on a test account or with the owner's go; never `scoutctl auth clear|sign-in|setup-token` on the
live setup.

1. **Confirm the cause.** Under `sandbox-exec` with the run profile and a login whose access token
   is stale, start `claude auth status`, and a headless start that stops at the org-settings handshake,
   before any model call (Phase 0 finds how). Record the kernel deny log. Expected:
   denies on the lock file and/or the Keychain path, and the "still being refreshed" error. Then
   the same unsandboxed: it refreshes.
2. **Find R1.** For `claude auth status` and `claude mcp list`, with a stale access token and no
   other Claude process running: does the Keychain item's modification time change? Does a fresh run
   then start without refreshing?
3. **Measure the access token's lifetime** from the Keychain item's modification times over a day
   with refreshes forced by R1. If it is shorter than the longest run (dreaming can run 2 h), R2 is
   needed.
4. **List R2's writes** from the deny log in step 1 and check that a profile with only those
   literals lets the run refresh.
5. **Check connectors load under `-p` with the login.** They did before the switch; confirm on
   the current CLI with `claude mcp list` (non-model) under the run's environment.

Phase 0's results go into this spec as an amendment (§6.2's choice, §6.3's list) before Phase 1.

**Where Phase 0 runs** *(decided by the maintainer, 2026-12-08)*. On the maintainer's own login,
in a window the maintainer clears of other Claude processes (coordinator and worker sessions
paused, the desktop app closed). Otherwise they refresh the shared login and spoil steps 2–3. An
agent writes the steps as one script that checks that no other `claude` process is running,
watches the Keychain item's attributes only, and never reads, prints, clears or replaces the
login. The coordinator schedules the window with the maintainer. Steps that need a stale access
token wait inside the window for it to go stale on its own; nothing forces it.

**If Phase 0 refutes the cause, or R1, R2 and R3 all fail** *(spec author's call)*: §7's ledger fields
and findings ship anyway (they catch this regression on any sign-in), and runs stay on the token
with `connectors.off_by_token` explaining why. The login path waits for a CLI that can refresh from
a sandbox. The spec is amended to say so.

**What shipped before Phase 0's amendment:** §7 and §8, which don't depend on how the refresh works,
and R3 as a stopgap (§6.2).
P1's sign-in decision is planned after the amendment.

## 10. Phases

1. **P0** measurement (§9). Not done. Gate: the owner reads the amendment.
2. **P1 engine:** `scoutctl auth prepare-run`, the wrapper change (§6.4), the owner switch and
   organization pin (§6.5), `auth.account_changed`, and R1 or R2 per Phase 0. §7's other fields and
   findings have shipped (table in §7). Tests: decision table
   (every reason), fallback when `prepare-run` is missing, the token never reaching argv or logs,
   the sandbox carve-out's `decide` model and kernel test if R2. Changelog fragment
   (`plugin/changelog.d/<slug>.fixed.md` and `.added.md`).
3. **P2 app:** the "Runs sign in with" row and `prepare-run`'s contract fixture, with its app copy
   and pins in one commit. "Sign in to Claude again" and the banner wiring have shipped (§7 table).
4. **P3 rollout:** the release switches installs on upgrade (§6.5). The maintainer's live setup is
   upgraded by the coordinator only, at a time of its choosing, and watched for a week:
   `connectors.unavailable` silent, no sign-in failure costing a run.

## 11. Non-goals

- Making a setup-token token load connectors (not possible; §2.1).
- Scout-owned OAuth for claude.ai connectors (approach B). The October connected-accounts spec
  stays the path for the engine's own pre-fetch, separately.
- Changing who refreshes the login for the user's interactive sessions.
- Any hosted service or shipped secret.

## 12. Left to the builder

- Where exactly `prepare-run`'s status call gets its environment (it must be the account's real
  `HOME` and config folder, not a run home).
- The margin default (4 h) can follow the awake-time run timeout once that lands per slot.
- Wording of the findings and buttons, within the plain-language rules the app already enforces.
