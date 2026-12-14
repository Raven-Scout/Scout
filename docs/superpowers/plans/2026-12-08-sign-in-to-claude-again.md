# Sign in to Claude again — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The Mac app knows when the owner's interactive Claude login ends, and one "Sign in to Claude again" action renews it through the browser, driven by a new `scoutctl auth login --json`.

**Architecture:** The engine reads the login with `claude auth status --json` (no model call), records `{method, ends_at}` in an owner-only state file, and drives `claude auth login` on the PTY runner #901 already uses. The app reads JSON only: it routes login findings to the new flow, renames the token flow "fallback", and posts one notification 5 days ahead.

**Tech Stack:** Python 3.12 (Typer, pytest) in `plugin/engine`; SwiftUI and Swift Testing in `apps/macos`.

**Spec:** `docs/superpowers/specs/2026-12-08-sign-in-to-claude-again-design.md`

## Global Constraints

- No token, credential, email-to-record or orgId ever printed, logged, written to the record or to a fixture. orgId never leaves the engine process.
- `claude auth status` timeout: 30 s. The login flow's time limit is `SIGN_IN_TIMEOUT_SECONDS` (15 min), as for setup-token.
- Record path: `~/.local/state/scout/scout-claude-login.json`, 0600, atomic, shape `{"schema_version": 1, "checked_at", "method", "ends_at", "source": "auth-status"|"auth-login"|"prepare-run"}`.
- `LoginRecord(schema_version: int, checked_at: datetime, method: str, ends_at: datetime | None, source: str)`, frozen, tz-aware UTC.
- Notification: at 5 days or fewer left, login mode only, at most one a day, yellow stage only.
- App wording: **Sign in to Claude again** (login), **Set up the fallback sign-in** (token).
- Never run `claude`, `claude auth login`, or `scoutctl auth clear|sign-in|setup-token|login` against the live setup. Tests use a fake `claude`.
- Affected tests only, under the shared build lock (`scripts/build-lock.py -- …`; it replaced the `~/.scout-worktrees/.build-lock` mkdir line, #934). Never `tests/unit/test_hook_probe.py`. Engine coverage ≥98%. Lint: ruff (cwd `plugin/engine`), `mypy scout`, versioning check.

## Review Focus

1. **`claude auth status` prints non-JSON, partial JSON or a newer `authMethod`:** the state is `unknown` (or the method is kept as a string), nothing crashes, and no record is written for `unknown`. Test in Task 1.
2. **The login CLI exits without "Login successful"** (declined in the browser, or killed): reason `cli_failed`, the status is re-read, and the sheet tells the truth (signed out vs nothing changed). Test in Task 3.
3. **"Login successful" is drawn but the CLI waits for Enter forever:** Enter is sent once, and a CLI that stays quiet is ended and counted as done, so the run doesn't sit until the time limit. Test in Task 2.
4. **The engine is older than the app** (no `auth login`, no `login` block): the app treats a missing `login` as unknown, and the login sheet reports "update Scout's engine" instead of hanging. Test in Task 5.
5. **A `runs.failing` streak whose newest failure is `auth_race`:** no sign-in button anywhere (banner, Health, run row). Test in Task 6.

---

### Task 1: Engine — read the login, the record, the `login` block

**Files:**
- Create: `plugin/engine/scout/claude_login.py`
- Modify: `plugin/engine/scout/claude_auth.py` (`AuthStatus` gains `login`; record writer and reader)
- Modify: `plugin/engine/scout/kb/hook_paths.py:120-162` (`CLAUDE_LOGIN_NAME`, `OWNER_STATE_NAMES`)
- Modify: `plugin/engine/scout/cli.py` (`auth status` reads the login and writes the record)
- Test: `plugin/engine/tests/unit/test_claude_login.py` (new), and the hook_paths owner-store tests (find them with `grep -rln OWNER_STATE_NAMES tests/unit`)

**Interfaces:**
- Produces (in `claude_auth.py`, so `health.py` imports nothing new):
  - `LOGIN_STATE_NAME = "scout-claude-login.json"`, and `login_state_path(home: Path | None = None) -> Path` (`~/.local/state/scout/…`)
  - `@dataclass(frozen=True) LoginState(checked_at: datetime, method: str, logged_in: bool, ends_at: datetime | None, email: str | None, problem: str | None, org_id: str | None = field(default=None, repr=False))`, with `days_left(now) -> int | None` and `to_dict(now) -> dict` (keys `method, logged_in, ends_at, days_left, checked_at, email, problem`; never `org_id`)
  - `LoginRecord` as in Global Constraints
  - `record_login_state(state: LoginState, *, source: str, home: Path | None = None) -> None` (no-op when `state.method == "unknown"`)
  - `read_login_record(home: Path | None = None) -> LoginRecord | None`
  - `AuthStatus.login: LoginState | None = None` (a new last field). `to_dict()` emits `"login": self.login.to_dict(now) if self.login else None`.
- Produces (in `claude_login.py`): `read_login_state(claude_bin: str, *, run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run, timeout: float = 30, now: datetime | None = None) -> LoginState`. It runs `[claude_bin, "auth", "status", "--json"]` with `env=claude_sign_in._clean_env()`, `capture_output=True, text=True`.

- [ ] **Step 1: Write the failing tests** in `test_claude_login.py`: a fake `run` returning canned stdout.
  - `test_reads_a_claude_ai_login`: stdout is `{"loggedIn": true, "authMethod": "claude.ai", "loginExpiresAt": "2026-12-30T10:00:00.000Z", "email": "alex@example.com", "orgId": "org-fake"}` → `method == "claude.ai"`, `ends_at == datetime(2026,12,30,10,tzinfo=UTC)`, `email == "alex@example.com"`, `org_id == "org-fake"`, `"org_id" not in to_dict(NOW)`, `"orgId" not in json.dumps(to_dict(NOW))`.
  - `test_the_env_has_no_token`: with `CLAUDE_CODE_OAUTH_TOKEN` and `ANTHROPIC_API_KEY` set via monkeypatch, the `env` the fake `run` receives has neither.
  - `test_unreadable_status_is_unknown`, parametrized over stdout `""`, `"not json"`, `"[]"`, and a `TimeoutExpired`, `FileNotFoundError` or `OSError` raised → `method == "unknown"` and `problem` in `{"status_failed", "status_timeout", "no_claude"}`.
  - `test_an_unknown_auth_method_is_kept`: `authMethod: "future_thing"` → `method == "future_thing"`.
  - `test_record_round_trip`: `record_login_state(state, source="auth-status", home=tmp)` and then `read_login_record(home=tmp)` gives the same `ends_at`/`method`. The file mode is `0o600`. Its JSON keys are exactly `{"schema_version","checked_at","method","ends_at","source"}`, and the text has no `alex@` and no `org-fake`.
  - `test_unknown_is_never_recorded`: there is no file afterwards.
  - `test_a_malformed_record_reads_as_none`: parametrized over garbage, a wrong type, a naive datetime and a missing key → None.
  - `test_auth_status_json_has_the_login_block`: via `CliRunner`, `scoutctl auth status --json` with the `claude_login.read_login_state` monkeypatch returning a fixed state has `out["login"]["ends_at"] == "2026-12-30T10:00:00Z"`, and the record exists.
  - Hook paths: `test_the_login_record_is_an_owner_store`: `"scout-claude-login.json" in hook_paths.OWNER_STATE_NAMES`.
- [ ] **Step 2:** Under the build lock, run `.venv/bin/python -m pytest tests/unit/test_claude_login.py -q` from `plugin/engine`. Expect FAIL (import errors).
- [ ] **Step 3:** Implement the interfaces above. Then:
  - Parse with `datetime.fromisoformat(s.replace("Z", "+00:00"))`.
  - Write the record like `safe_write`'s existing atomic helpers (temp file in the same folder, `os.replace`, 0600), with the parent made at 0700.
  - In `cli_auth_status`, build `st = replace(_ca.status(), login=claude_login.read_login_state(_si.claude_bin_or_default("")))`, then call `record_login_state(…, source="auth-status")`.
  - Keep the exit-code rule: a login problem doesn't change it.
- [ ] **Step 4:** Run the same tests, plus `tests/unit/test_cli_auth.py` and the hook-path tests. Expect PASS.
- [ ] **Step 5:** Commit: `feat(auth): read the Claude login's end date and record it for health`.

### Task 2: Engine — a generic PTY runner (setup-token unchanged)

**Files:**
- Modify: `plugin/engine/scout/claude_sign_in.py:542-694`
- Test: `plugin/engine/tests/unit/test_claude_sign_in.py` (existing tests must pass untouched), plus new tests in `test_claude_login.py`

**Interfaces:**
- Produces: `run_cli_on_pty(argv: list[str], *, on_event: Callable[[SignInEvent], None], settled: Callable[[str], bool], reply: tuple[str, bytes] | None = None, code_fd: int | None = None, timeout: float = SIGN_IN_TIMEOUT_SECONDS, clock: Callable[[], float] = time.monotonic) -> tuple[int | None, str]`
  - `settled(raw)` replaces `_settled(screen)`. Today's rule ("quiet for `_SETTLED_SECONDS` after settled") applies unchanged.
  - `reply = (marker, data)`: the first time `marker` appears in `strip_ansi(raw)`, `data` is written to the terminal once.
- `run_setup_token_on_pty(claude_bin, …)` keeps its signature and becomes `run_cli_on_pty([claude_bin, "setup-token"], settled=lambda raw: _SUCCESS_LINE in strip_ansi(raw[-20000:]) and find_token(raw) is not None, …)`.

- [ ] **Step 1: Write the failing tests** in `test_claude_login.py`, with a fake CLI script that requires a TTY:
  - `test_reply_is_sent_once_when_the_marker_shows`: the fake prints `Login successful. Press Enter to continue`, reads one line from stdin, writes `got-enter` to a log file, and exits 0 → the runner returns code 0, and the log holds exactly one `got-enter`.
  - `test_a_quiet_cli_after_success_is_ended`: the fake prints the marker, then sleeps 60 s without reading → it returns 0 within `_SETTLED_SECONDS + 3`.
- [ ] **Step 2:** Run them. Expect FAIL (`run_cli_on_pty` is undefined).
- [ ] **Step 3:** Refactor as in Interfaces. Keep every comment about draining, reaping and cancellation with the code it explains.
- [ ] **Step 4:** Run `tests/unit/test_claude_sign_in.py` and `tests/unit/test_claude_login.py`. Expect PASS, with zero changes to `test_claude_sign_in.py`.
- [ ] **Step 5:** Commit: `refactor(sign-in): share the PTY runner between setup-token and login`.

### Task 3: Engine — `scoutctl auth login --json`

**Files:**
- Modify: `plugin/engine/scout/claude_login.py`
- Modify: `plugin/engine/scout/cli.py` (new `@auth_app.command("login")`, beside `sign-in`)
- Test: `plugin/engine/tests/unit/test_claude_login.py`

**Interfaces:**
- Consumes: Task 1's `read_login_state`, `record_login_state`, `AuthStatus.login`. Task 2's `run_cli_on_pty`. From `claude_sign_in`: `SignInEvent`, `Cancelled`, `CliStuck`, `defer_cancel`, `sign_in_lock`, `lock_path`, `redact`, `last_error_line`, `SCHEMA_VERSION`.
- Produces:
  - `LOGIN_SUCCESS_LINE = "Login successful"`
  - `@dataclass(frozen=True) LoginResult(ok: bool, reason: str, message: str, login: LoginState | None, status: AuthStatus, account_changed: bool = False, runs_org_differs: bool | None = None)`, with `to_dict(now)` giving `{"schema_version": 1, "event": "done", "ok", "reason", "message", "login", "account_changed", "runs_org_differs", "token_stored": status.mode == "token", "status"}`
  - `login_argv(claude_bin: str, email: str | None) -> list[str]`, which is `[claude_bin, "auth", "login", "--claudeai"] + (["--email", email] if email else [])`
  - `log_in(store, *, claude_bin, on_event, code_fd=None, run_pty=run_cli_on_pty, read_state=read_login_state, pinned_org: Callable[[], str | None] = lambda: None, timeout=SIGN_IN_TIMEOUT_SECONDS, now=None, home=None) -> LoginResult`
  - `refused_login(store, refusal: LockRefusal, *, now=None) -> LoginResult`
- Reasons: `ok`, `busy`, `lock_failed`, `no_claude`, `cancelled`, `timed_out`, `cli_failed`, `cli_stuck`, `not_signed_in`, `status_failed`.
- The flow follows spec §5 steps 1–5. Events are `started`, `waiting_for_browser`, `code_prompt`, then `verifying` before the status re-read.
- The re-read and the record write happen on every outcome where the CLI ran (spec §5, "A failed or cancelled login…").
- Exit codes: 0 ok, 2 `no_claude`, else 1.

- [ ] **Step 1: Write the failing tests.** Use `log_in` with injected `run_pty` and `read_state`, except for one end-to-end test through `CliRunner` with a fake CLI.
  - `test_ok_records_and_reports_the_new_end_date`: before ends Dec 12, after ends Jan 9 → `ok`, `login.ends_at` is Jan 9, record source `auth-login`, and the events kinds are `["started", "waiting_for_browser", "verifying"]`.
  - `test_email_is_passed_only_when_known`: `login_argv("claude", None)` has no `--email`; with an email, it is the last two args.
  - `test_account_changed`: org ids differ → `account_changed is True`. Unknown on either side → False.
  - `test_runs_org_differs_uses_the_provider`: `pinned_org=lambda: "org-a"` and after `"org-b"` → True. Default → None.
  - `test_cli_failed_rereads_and_reports_signed_out`: `run_pty` returns `(1, "OAuth error: access denied")` and after is `logged_in False` → reason `cli_failed`, `login.logged_in is False`, and the message has no token.
  - `test_not_signed_in` (exit 0, but after isn't claude.ai), `test_status_failed` (after unknown), `test_timed_out` (`(None, "")`), `test_cancelled` (`run_pty` raises `Cancelled`), `test_cli_stuck`, `test_no_claude` (`OSError`).
  - `test_a_stored_token_is_untouched`: with a token saved first, `ok` leaves `store.read()` the same and `token_stored is True`.
  - `test_busy`: with the lock held, `scoutctl auth login --json` prints one `done` line with `reason == "busy"`.
  - `test_cli_end_to_end_with_a_fake_claude`: a fake CLI (TTY-only, as in `test_claude_sign_in.py`) prints a URL and `Login successful`, waits for Enter, and answers `auth status --json` from a state file it flips. The JSON lines end in `ok: true`, and no line contains `org-fake`.
- [ ] **Step 2:** Run them. Expect FAIL.
- [ ] **Step 3:** Implement `log_in` and the CLI command.
  - The command mirrors `cli_auth_sign_in`: the same lock, `no_core_dumps`, `cancel_on_signals`, stdin as `code_fd` when it isn't a TTY, and the `--claude-bin` option.
  - Without `--json` and without a terminal, it prints `"scoutctl auth login needs a terminal or --json"` and exits 2.
- [ ] **Step 4:** Run `test_claude_login.py`, `test_claude_sign_in.py` and `test_cli_auth.py`. Expect PASS. Run `.venv/bin/python -m pytest --cov=scout.claude_login --cov=scout.claude_auth --cov-report=term-missing tests/unit/test_claude_login.py tests/unit/test_claude_auth*.py`. Expect every new line covered.
- [ ] **Step 5:** Commit: `feat(auth): scoutctl auth login drives claude auth login for the app`.

### Task 4: Contract fixture

**Files:**
- Modify: `plugin/engine/tests/unit/test_claude_auth_contract.py`
- Regenerate: `plugin/engine/tests/fixtures/contract/claude-auth.json`, copied to `apps/macos/ScoutTests/Fixtures/claude-auth.json`
- Modify: `apps/macos/ScoutTests/Engine/ClaudeSignInTests.swift` (pins only; new decode tests come in Task 5)

**Interfaces:**
- Consumes: Tasks 1–3. A fixed `LoginState` per case: email `alex@example.com`, org `org-fake-a` / `org-fake-b`, ends `2026-12-12T09:00:00Z` → `2027-01-09T09:00:00Z`.
- Produces these docs: `status_with_login`, `status_login_unknown`, `status_signed_out`, `login_events`, `login_ok`, `login_account_changed`, `login_token_stored`, `login_cancelled`, `login_cli_failed`, `login_not_signed_in`, `login_busy`. Existing docs gain `"login": null` inside `status`.

- [ ] **Step 1:** Add the cases to `build()`. In `test_the_shapes_the_app_relies_on`, assert:
  - `docs["status_with_login"]["login"]["days_left"] == 5`
  - `docs["login_account_changed"]["account_changed"] is True`
  - `"org-fake" not in render(docs)`
- [ ] **Step 2:** Run `env SCOUT_REGEN_CONTRACT=1 .venv/bin/python -m pytest tests/unit/test_claude_auth_contract.py` (under the lock), then run it again without the variable. Expect PASS.
- [ ] **Step 3:** From the repo root: `cp plugin/engine/tests/fixtures/contract/claude-auth.json apps/macos/ScoutTests/Fixtures/claude-auth.json`. Update any pinned counts or keys in `ClaudeSignInTests.decodesTheSharedFixture` that changed.
- [ ] **Step 4:** Commit the fixture, the app copy and the pins together: `test(contract): claude-auth gains the login block and auth login documents`.

### Task 5: App — the login in the model and the service

**Files:**
- Modify: `apps/macos/Scout/Engine/ClaudeSignIn.swift`
- Modify: `apps/macos/Scout/Engine/ClaudeSignInService.swift`
- Test: `apps/macos/ScoutTests/Engine/ClaudeSignInTests.swift`

**Interfaces:**
- Produces:
  - `ClaudeSignIn.Login { method: String; loggedIn: Bool; endsAt: Date?; daysLeft: Int?; email: String?; problem: String?; var isClaudeLogin: Bool { method == "claude.ai" && loggedIn } }`
  - `Status.login: Login?`
  - `Outcome` gains `login: Login?`, `accountChanged: Bool`, `runsOrgDiffers: Bool?` and `tokenStored: Bool` (decoded from the done line)
  - `enum Flow: Sendable { case login, token }`
  - `ClaudeSignIn.loginButtonTitle = "Sign in to Claude again"` and `fallbackButtonTitle = "Set up the fallback sign-in"`. `buttonTitle` stays as an alias of `fallbackButtonTitle` so old call sites compile until Task 6 moves them.
  - `Command.login = "login"`, and `signIn(_ flow: Flow = .token)`, which uses `Command.login` for `.login`.
  - `Result.signedInAgain(Outcome)` for the login flow.
  - `loginFailureText(_ o: Outcome) -> (title: String, fix: String)` per spec §6.3: "Nothing changed: your login still ends <date>" when `o.login?.isClaudeLogin`, else "You're signed out of Claude now…". For `no_claude`, `cli_failed` and `cli_stuck`, details add "Do it in Terminal: claude auth login".
  - `startLoginWatch(every: TimeInterval = 6 * 3600)`: refresh now, on `NSWorkspace.didWakeNotification`, and on a repeating timer.

- [ ] **Step 1: Write the failing tests:**
  - `decodesTheLoginBlockAndLoginDocuments`: from the fixture docs of Task 4, `status_with_login.login.daysLeft == 5`, `login_account_changed.accountChanged`, and `login_token_stored.tokenStored`.
  - `aStatusWithoutLoginIsUnknown`: `login == nil`.
  - `signInAgainRunsAuthLoginAndEndsSignedInAgain`: a `ScriptedLauncher` with the `login_events` and `login_ok` lines, and the launched args `["auth","login","--json"]`.
  - `anEngineWithoutAuthLoginSaysUpdate`: the launcher's process exits 2 with no lines → `.failed`, and the problem's fix mentions Settings ▸ Engine.
  - `loginFailureWordsTellTheTruth`: cancelled while still signed in says "Nothing changed"; cli_failed while signed out says "signed out".
  - Extend `theAppRunsOnlyItsAuthCommandsAndNeverTouchesTheKeychain` so `login` is among the allowed commands.
- [ ] **Step 2:** Run with `xcodebuild test -scheme Scout -destination 'platform=macOS' -only-testing:ScoutTests/ClaudeSignInTests` plus every `*GuardTests` struct (zsh array). Expect FAIL.
- [ ] **Step 3:** Implement. `WireStatus` gains `login: WireLogin?`. `WireLine` gains `login`, `account_changed`, `runs_org_differs` and `token_stored`.
- [ ] **Step 4:** Run the same tests. Expect PASS.
- [ ] **Step 5:** Commit: `feat(app): read the Claude login and run scoutctl auth login`.

### Task 6: App — routing, sheet, Settings, Ready step

**Files:**
- Modify: `apps/macos/Scout/Engine/ClaudeSignIn.swift` (routing)
- Modify: `apps/macos/Scout/Health/RunOutcomeDisplay.swift:247-285` (`banner` returns `signInFlow: ClaudeSignIn.Flow?` instead of `offersSignIn: Bool`)
- Modify: `apps/macos/Scout/ControlCenter/RunHealthBanner.swift`, `apps/macos/Scout/Health/HealthView.swift:213-233,372-407` and `apps/macos/Scout/ControlCenter/RunDetailView.swift` (the button title and flow by finding)
- Modify: `apps/macos/Scout/Shell/ClaudeSignInSection.swift` (the environment action takes a `Flow`; new `ClaudeLoginPanel`; the token panel is titled as the fallback; the sheet takes a `flow`)
- Modify: `apps/macos/Scout/Shell/AppState.swift` (`requestClaudeSignIn(_ flow: ClaudeSignIn.Flow)`, `@Published var claudeSignInFlow`), `apps/macos/Scout/Shell/MainWindowView.swift:73-76`
- Modify: `apps/macos/Scout/Onboarding/OnboardingView.swift:275` (the Ready step's card is labelled as the fallback)
- Test: `ClaudeSignInTests.swift`, `ScoutTests/Health/RunHealthSurfacesTests.swift`

**Interfaces:**
- Produces: `ClaudeSignIn.signInFlow(for finding: RunHealth.Finding, runs: [RunLedgerEntry], status: Status?) -> Flow?`, per spec §6.2:
  - `auth.login_ending`, `connectors.off_by_token` and `connectors.unavailable` → `.login`
  - `auth.expired` → `.login` when `status?.mode != .token`, else `.token`
  - `auth.token_expiring` and `auth.token_unreadable` → `.token`
  - `runs.failing` → `.login` when the newest failure is `oauth_expired` and the mode isn't token; `.token` when it's `oauth_expired` in token mode; nil for `auth_race`
  - anything else → nil
- `isSignInFinding` is deleted. All callers use `signInFlow`.
- `signInFailureClasses` keeps `authrace` only for the run row's wording, not for a button.

- [ ] **Step 1: Write the failing tests** (`signInFlowTable`, parametrized over each row above, including Review Focus 5's `runs.failing` + `auth_race` → nil):
  - `theBannerOffersSignInAgainForLoginEnding`: the banner's first action title is "Sign in to Claude again".
  - `theBannerOffersTheFallbackForATokenExpiring`.
- [ ] **Step 2:** Run `ClaudeSignInTests`, `RunHealthSurfacesTests` and the guard suites. Expect FAIL.
- [ ] **Step 3:** Implement.
  - **Sheet:** for `.login`, it shows the spec §6.3 copy, with the email and date from `status.login`. It starts `signIn(.login)` on appear, as the token sheet does now. Results come from `Result.signedInAgain`: "Signed in. Runs can use your Claude login until <date>.", plus the `accountChanged` and `tokenStored` lines.
  - **Settings:** `ClaudeSignInSection` shows `ClaudeLoginPanel` first: "Your Claude login · ends <date>", or "signed out" / "couldn't check", with the button. Below it, a "FALLBACK SIGN-IN (NO CONNECTORS)" caption heads the existing panel, whose button title becomes `fallbackButtonTitle`.
  - Every button uses DS styles (the guard tests).
- [ ] **Step 4:** Run the same tests. Expect PASS.
- [ ] **Step 5:** Commit: `feat(app): Sign in to Claude again on login findings; token becomes the fallback`.

### Task 7: App — the 5-day notification and the watch

**Files:**
- Create: `apps/macos/Scout/Services/ClaudeLoginNotifier.swift`
- Modify: `apps/macos/Scout/Services/NotificationService.swift` (register the category), `apps/macos/Scout/AppDelegate.swift:97-120` (`NotificationClick.signInToClaude`), `apps/macos/Scout/Shell/AppState.swift` (start the watch after the engine is ready; feed status changes to the notifier)
- Test: `apps/macos/ScoutTests/Services/ClaudeLoginNotifierTests.swift` (new)

**Interfaces:**
- Produces:
  - `ClaudeLoginNotifier.category = "scout.claude.login"` and `actionID = "scout.claude.login.signin"`
  - `static func decide(status: ClaudeSignIn.Status?, lastPosted: (endsAt: Date, at: Date)?, now: Date, notifyOnFailure: Bool) -> Decision` with `enum Decision { case post(endsAt: Date, body: String), withdraw, nothing }`:
    - `post` when the mode is login, `login.isClaudeLogin`, `daysLeft` is 0–5, the preference is on, and there was no post for this `endsAt` in the last 24 h;
    - `withdraw` when a later `endsAt` than the last post is seen;
    - otherwise `nothing`.
  - The body is "Your Claude sign-in for Scout ends <weekday>, <date>". It never contains an email.
  - `AppDelegate.click` maps `actionID` and the default click on this category to `.signInToClaude`, which calls `appState.requestClaudeSignIn(.login)`.

- [ ] **Step 1: Write the failing tests:**
  - `postsOnceAtFiveDays` (6 days → nothing; 5 → post; same `endsAt` 3 h later → nothing; 25 h later → post)
  - `neverInTokenMode`, `neverWhenThePreferenceIsOff`
  - `withdrawsAfterARenewal`
  - `theBodyNamesTheDateNotTheEmail`
  - `clickOpensTheLoginSheet` (`AppDelegate.click` with `actionID` → `.signInToClaude`)
- [ ] **Step 2:** Run them with the guard suites. Expect FAIL.
- [ ] **Step 3:** Implement. Keep `lastPosted` in the app's own defaults under its own key, never in `com.scout.Scout` test runs. The Debug build uses its own bundle id. Start `startLoginWatch()` from AppState where the other engine watches start.
- [ ] **Step 4:** Run them. Expect PASS.
- [ ] **Step 5:** Commit: `feat(app): notify five days before the Claude login ends`.

### Task 8: Changelog, lint, PR

- [ ] **Step 1:** Add `plugin/changelog.d/claude-relogin.added.md`, with bullets for `scoutctl auth login`, the `login` block in `auth status --json` and the login record. Add `apps/macos/changelog.d/claude-relogin.added.md`, with bullets for Sign in to Claude again, the 5-day notification, and the token renamed as the fallback. Add `apps/macos/changelog.d/claude-relogin.changed.md` for "runs failing on auth_race no longer offer the token sign-in".
- [ ] **Step 2:** From `plugin/engine`, under the lock: `.venv/bin/ruff check scout tests && .venv/bin/ruff format --check scout tests && .venv/bin/mypy scout && .venv/bin/python -m scout.scripts.versioning check` (or the repo's documented equivalent), and `.venv/bin/python -m scout.scripts.changelog check`. Expect clean.
- [ ] **Step 3:** Push the branch and open a DRAFT PR with the template, ending with the Claude Code footer. Report to the "Scout coordinator" with the PR number. Don't merge.
