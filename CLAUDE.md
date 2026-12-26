# CLAUDE.md

Working notes for AI agents in the Scout monorepo.

## This repo holds two shipping artifacts

| Path | Artifact | Read next |
|---|---|---|
| `plugin/` | The Scout Claude Code plugin + Python engine (`scoutctl`) | `plugin/CLAUDE.md` |
| `apps/macos/` | The Scout macOS menu-bar app (SwiftUI) | `apps/macos/CLAUDE.md` |

**Work in the subtree that owns the change, and read that subtree's `CLAUDE.md`
first.** The two have different languages, test runners, and release flows.

## Vocabulary and decisions

- **`CONTEXT.md`** (repo root) is the glossary for both subtrees: one canonical word per concept, with the
  words to avoid. Use its terms in code, docs, issues and PRs. A word listed under _Avoid_ that still appears
  in code or UI is a rename waiting to happen, not a second meaning. A change that renames a term updates
  `CONTEXT.md` in the same PR.
- **`docs/adr/`** holds the decisions that are hard to reverse, surprising without context and a real
  trade-off, one per file. Read the ones touching your area; a change that reverses one adds a new ADR that
  supersedes it rather than editing the old one.

## Rules that span both subtrees

- **`.claude-plugin/marketplace.json` lives at the REPO ROOT**, not in `plugin/`.
  `claude plugin marketplace add` reads it from there. `plugin.json` — the
  canonical version — lives at `plugin/.claude-plugin/plugin.json`. Its scout
  entry pins a `git-subdir` source to the **`stable` branch** (#362), so installs
  get the latest release, never `main`'s tip. Only `release.sh finalize` moves
  `stable`. Never point the entry back at `"./plugin"`, and never push `stable`
  by hand except to run the recovery command `finalize` prints.
- **`plugin/.claude-plugin/marketplace.json` makes `plugin/` its own marketplace
  root**: the root manifest with only the scout entry, sourced `"./"`. Hosts
  that serve a checkout and can't follow `git-subdir` (Agnes) read it from a
  `vX.Y.Z` tag, never `main` (see `plugin/README.md`), and Scout.app's engine
  bundle ships it (`bundle-engine.sh` fails if it differs from what it would
  generate). Its version is a release version file like the others; when the
  root entry changes, change this one to match, keeping `"./"`.
- **Everything the plugin needs at runtime must stay under `plugin/`.**
  `CLAUDE_PLUGIN_ROOT` resolves to the materialized `plugin/` subtree only; a
  plugin file that reaches outside it is broken for every installed user, and
  nothing in this repo will tell you.
- **One version, one tag, one release.** Scout's app and plugin share one version `X.Y.Z`. It lives in
  `plugin/.claude-plugin/plugin.json`, the root `marketplace.json`, `plugin/.claude-plugin/marketplace.json`, `plugin/engine/pyproject.toml`,
  `plugin/engine/scout/__init__.py`, and every `MARKETING_VERSION` in `apps/macos/Scout.xcodeproj`;
  `versioning check` (CI: `contract`) fails on drift. From v0.16.0 every release is ONE tag `vX.Y.Z`, cut
  with `scripts/release.sh prepare` then `finalize`; release candidates are `vX.Y.Z-rc.N`, cut with `rc` from
  `release/vX.Y.Z`. Never create `app/v*` or `plugin/v*` tags; the existing ones (`app/v0.1.0`–`app/v0.14.0`,
  `plugin/v0.14.0`, `plugin/v0.15.0`) are history, and no workflow runs on them any more (`release-plugin.yml`
  and `plugin/scripts/release-plugin.sh` were retired after v0.16.0). The app was never released as 0.15.0. Bare `v0.4.0`–`v0.13.0` are the plugin's pre-monorepo releases. Agents never
  run `finalize`/`rc` for real.
- **A changelog entry is a fragment file, never an edit to a CHANGELOG.** Add
  `plugin/changelog.d/<branch-slug>.<section>.md` (plugin and engine) and/or
  `apps/macos/changelog.d/<branch-slug>.<section>.md` (app): `<branch-slug>` is
  your branch name after its last `/`, `<section>` one of `added`, `changed`,
  `fixed`, `removed`, `security`, `deprecated`, `performance`, `documentation`,
  `upgrade-notes`, and the content the entry's `- ` bullets, no headings
  (format: `plugin/changelog.d/README.md`). `scripts/release.sh prepare`
  assembles them into `## [X.Y.Z]` and deletes them. If the slug is generic or
  reused, add a short random suffix, and never edit a fragment main already
  has. There is no `## [Unreleased]` section; never add one, and never touch a
  `## [X.Y.Z]` section main already has: `contract` runs
  `python -m scout.scripts.changelog check` and fails on a bad fragment or an
  `[Unreleased]` heading and, on PRs and in the merge queue (not on the push
  to main), on a changed existing fragment or a changed versioned section.
  Two exceptions: a PR into `release/vX.Y.Z` edits `[X.Y.Z]` directly and
  adds no fragment (one there would never reach X.Y.Z), and a deliberate fix
  to a published entry ends a commit message with the trailer
  `Changelog-Edit-Released: X.Y.Z <why>`.
- **Issue and PR numbers come from two repos.** This repo is the former
  `Raven-Scout/scout-plugin`, renamed `Raven-Scout/Scout` when the app moved in,
  so its own `#N` numbering is scout-plugin's. The old app repo is
  `Raven-Scout/scout-app-legacy` (archived). A bare `#N` in `apps/macos/` files
  or in a pre-move app commit subject, and any `Raven-Scout/Scout#N` written
  before the move, means `Raven-Scout/scout-app-legacy#N`. Link old app items
  there; never rewrite them to a bare `#N` here.
- **Contract artifacts are generated, never hand-edited.** The connector roster
  and schedule snapshot each have ONE canonical file under
  `plugin/engine/scout/`, generated from its `.yaml`, and every client copy
  under `apps/*/` is a byte copy of it. To change one, from `plugin/engine`:
  edit `scout/connectors.yaml` (or `scout/defaults/schedule.yaml`), regenerate
  the canonical file with
  `.venv/bin/python -m scout.scripts.connectors_snapshot --no-also-write-app-fixture`
  (or `schedule_snapshot`), then from the repo root `cp` it over every client
  copy `contract.yml` checks. **Always pass
  `--no-also-write-app-fixture`** — the default also writes into a sibling
  `~/scout-app` checkout outside this repo, and never into `apps/`.
  `contract.yml` fails the build if a copy drifts. See
  `docs/superpowers/specs/2026-09-03-monorepo-consolidation-design.md` §7.
- **Contract fixtures have ONE copy: `plugin/engine/tests/fixtures/contract/`.**
  The engine's tests read them by path; the app's tests read the same files
  from their bundle. `ScoutTests` has a synchronized group, `ContractFixtures`,
  on that folder, so Xcode copies every file in it into `ScoutTests.xctest` and
  `Bundle(for: FixtureAnchor.self).url(forResource:withExtension:)` finds it by
  name (#944). There is no app copy, no checksum pin and no `cp` step, and a
  new file in the folder reaches the app's tests with no project edit. Never
  add a copy under `apps/`: `contract.yml` fails on one (and Xcode refuses two
  resources with one name).
  - **A generated fixture is never hand-edited.** Change the builder in its
    test (a new field or state goes into the builder, never the JSON), then
    from `plugin/engine` run
    `env SCOUT_REGEN_CONTRACT=1 .venv/bin/python -m pytest tests/unit/<its test>.py`
    and commit the fixture with whatever app test expectations ("pins") it
    moves — one commit, like any cross-cutting change. Each generating test
    fails on drift in a normal run, and `contract.yml` regenerates every
    fixture whose test honours `SCOUT_REGEN_CONTRACT` and fails if the tree
    changed. A change to a fixture also runs app-ci.

    | Fixture | Output of | Generated by `tests/unit/…` | The app reads it in |
    |---|---|---|---|
    | `doctor-run-health.json` | the doctor's `run_health` | `test_doctor_run_health_contract.py` | `DoctorReportTests`, `HealthVerdictTests` |
    | `connector-alerts.json` | `.scout-logs/connector-alerts.json` (`render_alerts_state` in `connector_health_report.py`) | `test_connector_alerts_contract.py` | `ConnectorAlert.parseFile` (`ConnectorAlertContractTests`) |
    | `usage-summary.json` | `scoutctl budget usage --json` (`scout/scripts/usage_summary.py`) | `test_usage_summary.py` | `ScoutUsageService` (`ScoutUsageServiceTests`) |
    | `protection-status.json` | `scoutctl protection status --json` | `test_run_protection_contract.py` | Run protection card (`RunProtectionTests`) |
    | `run-ledger.json` | `scoutctl runs --json` (`scout/run_ledger.py`) | `test_run_ledger_contract.py` | Health panel, `RunLedger.parse` (`RunLedgerContractTests`) |
    | `changes.json`, `engagement.json`, `changes-digest.json` | `scoutctl changes --json`, `engagement --json`, `changes digest --json` | `test_changes_contract.py` | `ChangesContractTests` |
    | `lab-list.json`, `lab-list-detached.json`, `lab-thread.json` | `scoutctl lab list --json`, `lab show --json` (`scout/lab/summary.py`) | `test_lab_contract.py` | `LabContractTests` |
    | `kb-usage.json` | `scoutctl kb usage --json` (`scout/kb/usage/report.py`) | `test_kb_usage_contract.py` | no app reader yet |
    | `delegate-status.json` | `scoutctl delegate status --json` (#550) | `test_delegate_status_contract.py` | Agent copies card, `DelegateStatus.parse` (`DelegateStatusTests`) |
    | `inbox-review.json` | `scoutctl inbox review … --json` (#550 V4b3) | `test_inbox_review_contract.py` | `InboxReviewTests` |
    | `claude-auth.json` | `scoutctl auth status \| sign-in \| verify \| clear --json` (#894) | `test_claude_auth_contract.py` | `ClaudeSignIn` (`ClaudeSignInTests`) |
    | `resolve-prompt.json` | `scoutctl health resolve-prompt <kind> <key> --json` | `test_resolve_prompt_contract.py` | `ResolvePrompt.parse` (`ResolvePromptContractTests`) |
    | `run-progress.alive` | `.scout-logs/.scout-session.lock.alive` from `scoutctl progress watch` | `test_run_progress.py` | `RunProgress` (`RunProgressTests`) |
    | `vault-layout.json` | `scoutctl vault layout --json` (`scout/layout.py`, layout v2, ADR 0011) | `test_vault_layout_contract.py` | `VaultLayout` constants (`VaultLayoutContractTests`) |
    | `questions.json` | `scoutctl questions list --json` (`scout/questions/report.py`) | `test_questions_contract.py` | Questions page, `QuestionsDocument.parse` (`QuestionsContractTests`) |
    | `context-note.json` | a context note's Key facts, Timeline, retained prose and Carried detail, legacy formats included (synthetic cases) | `test_context_note_contract.py` | `ContextNoteContent` (`ContextNoteContractTests`) |

    Every JSON document is versioned by `schema_version`. `connector-alerts.log`
    is for people; neither side parses it. The app reads the three changes
    documents through `scoutctl changes snapshot --json` (them under `changes`,
    `engagement` and `digest`), which has no fixture of its own. The run log is
    not progress: `.lock.alive` is (review of #701). No fixture carries a key,
    token, sign-in secret, vault path, note name or file body: builders use fake
    tokens, a fake keychain and made-up home folders. A vault path the app
    hardcodes goes in `Shell/VaultLayout.swift` and gets a pin in
    `VaultLayoutContractTests`; a new layout key goes in `scout/layout.py`,
    never the JSON.
  - **Hand-written fixtures** have no generator; edit the one file.
    `parser-corpus.json`: keep `EXPECTED_SHA256` in
    `plugin/engine/tests/unit/test_parser_corpus_checksum.py` at its new
    `shasum -a 256`, and copy it into scout-iOS-app, which vendors one in its
    own repo (see `apps/macos/CLAUDE.md`). `topic-board-files.json`: both sides'
    tests read it as is. `privacy-corpus.json`: see `plugin/CLAUDE.md`.
- **Never edit a `*.snapshot.json` by hand.** That is what broke the shipped
  connector roster for four months.
- **Plugin history was absorbed with `git subtree`, SHAs preserved.** `git blame
  plugin/<file>` crosses the merge to the original commits, but `git log --
  plugin/<file>` stops at the merge commit — for a plugin file's earlier
  history run `git log <subtree-merge>^2 -- <path without the plugin/ prefix>`
  (the first subtree merge is the commit titled "absorb scout-plugin into
  plugin/").

## Running tests locally: the shared build lock

Agent sessions in parallel worktrees on one machine take turns running tests,
so they don't starve each other. Wrap every local test, build or lint run that
takes real CPU in `scripts/build-lock.py`:

```bash
cd plugin/engine
../../scripts/build-lock.py -- nice -n 10 .venv/bin/python -m pytest tests/unit/test_x.py -q
```

- It holds an `flock` on `~/.scout-worktrees/.build-lock.flock` for as long as
  the command runs. The kernel drops it when the holder exits however it exits,
  so a killed session never blocks the others.
- A waiter prints `waiting on <pid · worktree [branch] · command> since <time>`.
  `scripts/build-lock.py --status` shows the holder without waiting.
  `--timeout SECONDS` gives up (exit 75) instead of waiting forever.
- The command runs in its own process group. SIGINT, SIGTERM and SIGHUP go to
  the whole group, and after one the lock is released only once nothing in the
  group is left (what is still running 10 s later is killed; a process the
  helper may not kill stops holding it 10 s after that). Otherwise the
  lock is released when the command exits. The exit status is the command's,
  or 128+N after signal N.
- The command inherits the lock, so killing only the helper with SIGKILL keeps
  it held until the command ends; waiters then see "its command, pid N, is
  still running". Never delete `.build-lock.flock`.
- It also holds the old `~/.scout-worktrees/.build-lock` directory while it
  runs, so it and sessions still using the old
  `until mkdir ~/.scout-worktrees/.build-lock …` line never overlap. Don't
  write that line any more, and never `rmdir` the directory by hand. The
  helper takes over its own leftovers at once, but waits for an old-style
  directory: there is no reliable way to tell a live owner from a dead one.
  It takes one over only once it is older than `--legacy-max-age` (3 h by
  default), or now with `--force-legacy` once you have checked its owner is
  gone.
- Tests of the helper point it elsewhere with `SCOUT_BUILD_LOCK_DIR`; never
  test against the real lock directory.

Which tests to run: `scripts/affected-tests.py [BASE]` prints the engine test
files a change can reach (relative to `plugin/engine`), or `tests/` when it
can't be sure, which for most engine changes it can't. `--heuristic` follows
only the engine's module-level imports and can miss tests: a quick loop, never
the last check. CI's Ubuntu legs run the suite in two parts
(`pytest --suite-part=gate|rest`, `plugin/engine/tests/_suite_parts.py`); a
new gate test file belongs in `GATE_PATTERNS` there.

## Cross-cutting changes

A change touching both subtrees (a new `scoutctl` subcommand the app calls, a
snapshot schema change) lands as ONE commit, and `contract.yml` is the gate.
That is the entire reason these repos were merged — do not split such a change
across two PRs out of habit.

## Agent skills

### Issue tracker

Scout Next (`de-scout-next`) tickets are draft items on the "Scout Next" project board for now; everything else
is GitHub issues in `Raven-Scout/Scout`. See `docs/agents/issue-tracker.md`.

### Triage labels

The five default roles, each label named after its role (`needs-triage`, `needs-info`, `ready-for-agent`,
`ready-for-human`, `wontfix`); only `wontfix` exists yet, the rest are created on first use. See
`docs/agents/triage-labels.md`.

### Domain docs

Single-context. See "Vocabulary and decisions" above and `docs/agents/domain.md`.
