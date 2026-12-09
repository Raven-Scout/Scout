# Sign in to Claude again — design

Status: **approved by the maintainer (2026-12-08)**, approach A. Calls the spec author made are marked
*(author's call)*.
Builds on: #894 / #901 / #905 ("Sign in with Claude", `scoutctl auth sign-in`), run health's
`auth.expired`.
Companion: `2026-12-08-run-login-connectors-design.md` (#916), which owns how runs choose and refresh
their sign-in. This spec is the re-login action its §8 sketches. The split between the two, and with
the session that adds the `auth.login_ending` finding, is in §3.

## 1. Why

Scheduled runs sign in with the owner's interactive Claude login again, because a long-lived
`claude setup-token` token gets none of the user's claude.ai connectors (Slack, Granola, Gmail,
Calendar, …). That login has a fixed end date (`claude auth status --json` → `loginExpiresAt`), and
using Claude Code doesn't extend it. Today, renewing it means opening Terminal, starting `claude` and
typing `/login`, usually after runs have already failed.

The Mac app should notice the end date coming, and runs that failed on an expired login. It should
then offer one action, **Sign in to Claude again**, that walks the user through the browser sign-in
with no Terminal.

## 2. Goals, non-goals, anti-goals

Goals
- The app knows when the login ends, with no model call, and keeps that date fresh.
- One button renews the login. It appears on the banner, the Health page, a notification, Settings
  and first-run setup.
- The engine drives the CLI. The app only reads JSON, as with #894.

Non-goals (owned elsewhere, §3)
- Refreshing the login before or during a run. Choosing login vs token per run. The token fallback
  inside runs. The org pin. The `auth runs` switch.
- The `auth.login_ending` finding itself.
- Changes to `claude-with-retry.sh`.

Anti-goals: what would make this a failure even if it works
- Any token or credential value printed, logged, returned, written to a fixture or shown in the app.
- A flow that silently signs the owner in to a different account or organization than runs used.
- A second copy of the PTY driver, or `claude` started by the app itself.
- The token flow removed. It stays as the fallback for owners without connectors.

## 3. Who owns what

| Piece | Owner |
|---|---|
| `scoutctl auth login --json` (this spec, §5) | this spec |
| `login` block in `scoutctl auth status --json` (§4.2) | this spec |
| The login record `~/.local/state/scout/scout-claude-login.json` and its single writer `claude_auth.record_login_state` (§4.3) | this spec |
| App: sheet, banner and Health routing, notification, Settings, first-run, periodic status check (§6) | this spec |
| `auth.login_ending` finding (yellow 5 days ahead, red on the day), reading the record | the "token-drops-connectors" work |
| `auth prepare-run`, the wrapper, `auth runs login\|token`, the org pin, `connectors.*` findings, refresh R1/R2/R3 | #916 |

`prepare-run` will call the same `record_login_state` writer (source `prepare-run`), so health only
ever reads the record and never runs the CLI.

## 4. Engine: reading the login

### 4.1 `claude_auth.read_login_state`

Runs `<claude> auth status --json` (no model call):

- **Environment:** `claude_sign_in._clean_env()`, so `CLAUDE_CODE_OAUTH_TOKEN`, API keys and provider
  variables are removed and the status describes the stored login, not a token. `HOME` and
  `CLAUDE_CONFIG_DIR` are this process's own: the account's real ones, the same config folder runs
  use. The app's engine calls run unsandboxed.
- **Timeout:** 30 s. A slow call is normal: it may take the CLI's shared refresh lock (#916 §2.2). On
  timeout or a failed call, the state is `method: "unknown"` with `problem` set (`status_timeout`,
  `status_failed`, `no_claude`). An unknown state is never written to the record.
- **What it reads:** `loggedIn`, `authMethod`, `loginExpiresAt`, and, for the login flow only,
  `email` and `orgId`. Every other key is ignored. `orgId` never leaves the engine process. `email`
  appears only in `auth status --json` and `auth login --json` (the app shows "sign in as …"),
  never in the record.
- **Returns** `LoginState(checked_at, method, logged_in, ends_at, email, problem)`, plus an
  `org_id` field excluded from every `to_dict`.

### 4.2 `scoutctl auth status --json`

`AuthStatus.to_dict()` gains `"login"`: `null` unless the caller read it. `auth status` always reads
it, and so do the `status` objects inside `auth login --json`. `auth sign-in`, `verify` and `clear`
don't, so they stay fast and unchanged.

```json
"login": {"method": "claude.ai", "logged_in": true, "ends_at": "2027-01-05T12:00:00Z",
          "days_left": 28, "checked_at": "2026-12-08T20:00:00Z",
          "email": "alex@example.com", "problem": null}
```

`method` takes the CLI's `authMethod` values (`claude.ai`, `oauth_token`, `api_key`,
`api_key_helper`, `third_party`, `none`) plus `unknown`. The app treats any other value as unknown.
`schema_version` stays 1: the block is additive, and the app's decoder ignores unknown keys today.
*(author's call; the builder checks that `WireStatus` really tolerates it, else bumps to 2.)*

### 4.3 The login record

`~/.local/state/scout/scout-claude-login.json`, atomically written (temp file plus rename, 0600) by
`claude_auth.record_login_state(state, *, source, home=None)`:

```json
{"schema_version": 1, "checked_at": "…Z", "method": "claude.ai", "ends_at": "…Z" | null,
 "source": "auth-status" | "auth-login" | "prepare-run"}
```

- It holds no email, no orgId, nothing secret.
- It is written whenever a read succeeded (`method != "unknown"`). `auth status` writes source
  `auth-status`; `auth login` writes `auth-login`.
- The name goes into `OWNER_STATE_NAMES` (`kb/hook_paths.py`), so both sandbox layers protect it and
  a run can't forge it to silence `auth.login_ending`.
- The name carries Scout's prefix like the other protected tokens (`scout-agent-auth.json`), so no
  vault file would match it *(author's call; #916's draft says `claude-login.json`, and the companion
  session is told)*.
- A gate change, so the gate's tests and the replay over the last 50 scheduled runs run as for every
  new owner store.
- `claude_auth.read_login_record(home=None) -> LoginRecord | None` is the one reader. It returns
  None on a missing or malformed file, and the finding's owner uses it.
  `@dataclass(frozen=True) LoginRecord(schema_version: int, checked_at: datetime, method: str,
  ends_at: datetime | None, source: str)`, with datetimes timezone-aware UTC.

## 5. Engine: `scoutctl auth login --json`

Same shape as `auth sign-in --json` (JSON lines, then one result document, versioned
`schema_version: 1`), so the app reuses its line reader and event parser.

1. Take the same sign-in lock as `auth sign-in` and `auth clear` (`claude_sign_in.sign_in_lock`). If
   it is held, the result is `busy` and nothing runs.
2. `before = read_login_state()`.
3. Run `<claude> auth login --claudeai` on a pseudo-terminal, adding `--email <before.email>` when
   one is known (`--email` is on CLI 2.1.337: "Fill in the email address on the login page"):
   - **The PTY runner is shared with setup-token, not copied.** `run_setup_token_on_pty` becomes a
     thin wrapper over a generic `run_cli_on_pty(argv, *, done, on_event, code_fd, timeout, …)` that
     keeps today's behaviour: process group, cancellation, terminal-query answers, drain, stuck-CLI
     detection, no core dumps.
   - **Events** are the ones `sign-in` emits: `started`, `waiting_for_browser` (with the sign-in URL
     when seen, checked by `is_sign_in_url`), `code_prompt` ("Paste code here"; the code arrives on
     stdin as today).
   - **Done** when the screen shows `Login successful`. The runner then sends Enter (the CLI waits
     for it) and waits for the exit, with the same settle and drain limits.
   - Every CLI line that reaches a message goes through `redact`.
4. Emit `verifying`, then `after = read_login_state()`. No model call: the status call is the check.
5. Result document:

```json
{"schema_version": 1, "ok": true, "reason": "ok", "message": "…",
 "login": { …after, as in 4.2… },
 "account_changed": false,
 "runs_org_differs": null,
 "token_stored": false,
 "status": { …AuthStatus.to_dict() with login… }}
```

- `reason`: `ok`, `busy`, `no_claude`, `cancelled`, `timed_out`, `cli_failed`, `cli_stuck`,
  `not_signed_in` (the CLI exited but `after` isn't a `claude.ai` login), `status_failed` (the CLI
  said success but status couldn't confirm it).
- `account_changed`: true when both `before.org_id` and `after.org_id` are known and differ. Email is
  not compared (one email can hold several organizations).
- `runs_org_differs`: from an optional `pinned_org: Callable[[], str | None]` provider that returns
  None until #916's `auth runs` pin exists, so this stays null today. It is in the schema now so the
  sheet can later warn "runs use a different organization" without a schema change.
- `token_stored`: a stored long-lived token still wins for runs until #916's P1 ships. The sheet says
  so (§6.3).
- On `ok`, `after` is recorded (source `auth-login`). On failure, `after` is still recorded if it was
  read: the record stays truthful either way.
- **A failed or cancelled login may or may not leave the old one in place.** The CLI's behaviour
  isn't documented, and it can't be measured without a live sign-in. So every failure re-reads the
  status (step 4 runs on failure too), and the result carries `login`. The sheet then says either
  "Nothing changed: your login still ends <date>" or, when `after` shows no `claude.ai` login, a red
  "You're signed out of Claude now: scheduled runs will fail until you sign in". It never assumes
  *(author's call)*.
- Exit codes match `sign-in`: 0 ok, 2 `no_claude`, 1 everything else.
- `auth login` without `--json` prints the same steps as sentences (for Terminal users), and refuses
  with a pointer to the app when there is no terminal and no `--json`.

The stored token is never read, written or removed here.

## 6. App

### 6.1 Knowing the end date

`ClaudeSignInService` runs `scoutctl auth status --json` on launch, on wake
(`NSWorkspace.didWakeNotification`), when the Settings card appears, and every 6 h. A run in progress
or a timeout keeps the last known state; it is never shown as an error. Each successful status call
also refreshes the record (§4.3), which is what health's `auth.login_ending` reads. Health's own
5-minute poll then picks the finding up with no extra work.

### 6.2 When the button appears

| Finding (from run health) | Action offered |
|---|---|
| `auth.login_ending` (yellow, then red on the day) | **Sign in to Claude again** |
| `auth.expired`, runs signed in with the login (`auth status` mode `login`) | **Sign in to Claude again** (red) |
| `auth.expired` with a stored token, `auth.token_expiring`, token unreadable | the token flow as today, its button renamed **Set up the fallback sign-in** |
| `runs.failing` whose newest failure is `oauth_expired`, login mode | **Sign in to Claude again** |
| `auth_race` (also `runs.failing` after it), `org_settings` | none. Signing in again doesn't fix `auth_race`, and the token would cost every run its connectors; the Health text says a fix is coming *(decided by the maintainer, 2026-12-08)*. This replaces today's routing of `auth_race` streaks to the token sign-in (#893) |
| #916's `connectors.off_by_token`, `connectors.unavailable` (when they land) | **Sign in to Claude again** |

`ClaudeSignIn.isSignInFinding` becomes a function that returns which flow (login, token or none).
The banner, Health page and run detail use it. A finding id the app doesn't know offers nothing.

### 6.3 The sheet

```
Sign in to Claude again
Scout's scheduled runs use your Claude login, which ends Dec 12.
Your browser will open to sign in as alex@example.com.
                                        [Cancel]  [Open browser]
  → Waiting for your browser…   (a code field appears if the page shows one)
  → Checking the sign-in…
  → ✓ Signed in. Runs can use your Claude login until Jan 9.
```

- `account_changed`: "You signed in to a different Claude organization than before. Scheduled runs
  will use it." plus a Details line. (The org pin's stronger warning comes with #916.)
- `token_stored`: "Scheduled runs still use the fallback token (no connectors) until Scout can switch
  them over." until #916 P1; the builder words it within the app's plain-language rules.
- Failures: a plain sentence per `reason`, with the engine's message under Details. On `no_claude`,
  `cli_failed` or `cli_stuck`, Details also offers "Do it in Terminal: `claude auth login`" with a
  copy button. That is the only place Terminal is mentioned.
- Cancel stops the engine command (as the token sheet does today).
- Whether it is a new view or a mode of the existing sign-in sheet is the builder's call.

### 6.4 Notification

A new category, `scout.claude.login`, with one action, **Sign in again**, that opens the app and the
sheet.
- **Driven by the app's own status check (§6.1), not by the finding** *(author's call)*: posted when
  `login.days_left` first drops to 5 or below for a given `ends_at`, and only while `auth status`
  mode is `login` (no stored token: with a token, the login ending doesn't stop runs). This makes
  the notification independent of when the `auth.login_ending` finding lands.
- **Yellow stage only.** The red stage (the day itself, `auth.expired`) is already notified by the
  engine's `health_notify` (desktop and Telegram, with its own reminders) and the wrapper's daily
  alert. The app adds nothing there, so the owner isn't notified twice *(author's call)*.
- At most one a day.
- Withdrawn when a status check shows a later `ends_at`.
- It follows the existing "notify on failure" preference.
- The body names the date ("Your Claude sign-in for Scout ends Thursday, Dec 12"), never an email.

### 6.5 Settings and first-run

- **Settings ▸ Claude sign-in** leads with "Your Claude login · ends Dec 12" (or "signed out" /
  "couldn't check") and **Sign in to Claude again**. Below it, "Fallback sign-in (no connectors)"
  holds today's token card, its button renamed **Set up the fallback sign-in**, with #894's status
  and sign-out unchanged.
- **First-run setup** *(author's call)*: the "Check this Mac" step runs before the engine is
  installed, so it can't use an engine command. Its own `claude auth status` check and Terminal
  hand-off for `claude auth login` stay as they are; moving that step off Terminal is a follow-up.
  On the Ready step, the token card is relabelled as the fallback ("Set up the fallback sign-in (no
  connectors)") and is no longer presented as the way runs sign in.

## 7. Contract

- `plugin/engine/tests/fixtures/contract/claude-auth.json` gains documents for:
  - `status_login` (with the `login` block), `status_login_unknown` and `status_signed_out`;
  - `login_ok`, `login_account_changed`, `login_token_stored`, `login_cancelled`,
    `login_cli_failed`, `login_not_signed_in`, `login_busy`.
- It is regenerated with `SCOUT_REGEN_CONTRACT=1` from `test_claude_auth_contract.py`'s builder
  (fake CLI, fake email `alex@example.com`, no real token). It is byte-copied to
  `apps/macos/ScoutTests/Fixtures/claude-auth.json`, and the pins in `ClaudeSignInTests` are updated,
  all in one commit.
- The record's shape is pinned by an engine unit test. The app doesn't read it.

## 8. Testing

- **Engine:**
  - `read_login_state` against a fake `claude` that prints each status shape, plus a timeout and a
    crash. Asserts that orgId and email never reach the record or the logs.
  - `auth login` end to end with fake CLIs on the PTY: success with and without a code, a pasted
    code, cancel, timeout, stuck, a non-zero exit, `not_signed_in`, `account_changed`, busy lock,
    `--email` passed only when known.
  - The setup-token tests still pass unchanged through the generic runner.
  - The gate's owner-store tests cover the new name.
  - Coverage stays ≥98%.
- **App:**
  - Routing table (§6.2) and notification policy (first, red, at most daily, withdraw).
  - Periodic-check scheduling with a fake clock.
  - Sheet states from the fixture.
  - Plus every `struct .*GuardTests` suite.
- **Manual:** a Debug build with its own bundle id, against a fake `claude` on `PATH` (no live sign-in).
  Nobody runs `claude auth login`, `/login`, `scoutctl auth clear|sign-in|setup-token` or logout
  against the maintainer's live setup. The first real renewal is the maintainer's own, through the
  coordinator.

## 9. Delivery

One PR (engine and app; `contract.yml` is the gate), draft, held for review.

Ordering with the "token-drops-connectors" work, which edits the same files (`claude_sign_in.py`
around `verify_token`, `cli.py`'s auth commands, `claude_auth.py`, the claude-auth contract) *(author's
call)*:
- This PR branches from `main`, not from that one.
- Whichever merges second rebases, then regenerates `claude-auth.json` and its app copy and pins in
  its own commit.
- That work's `auth.login_ending` reads this PR's `read_login_record` through
  `getattr(claude_auth, "read_login_record", None)`, so it stays silent until this PR lands. Its
  fix text is one constant, `_LOGIN_FIX` in `health.py` ("claude auth login" today). Whichever PR
  merges second changes it to `scoutctl auth login`.
- The app's routing for `auth.login_ending` is in this PR either way: an id the engine doesn't emit
  yet simply never matches. It carries changelog
fragments:
- `plugin/changelog.d/<slug>.added.md`: `scoutctl auth login`, the `login` block, the record;
- `apps/macos/changelog.d/<slug>.added.md`: Sign in to Claude again, the notification, Settings.

## 10. Left to the builder

- The exact refactor of the PTY runner, as long as setup-token's behaviour and tests are unchanged.
- The sheet's layout, and whether it shares a view with the token sheet.
- Wording, within the app's plain-language rules and guard tests.
- How the 6-hour timer is scheduled (a `Timer` or a task loop), and wake handling.
