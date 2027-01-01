# Scout.app

A macOS companion app for the [Scout](../../plugin) Claude Code plugin.

Scout is an autonomous knowledge-management and daily-briefing system that runs as scheduled Claude Code sessions. The plugin does the work; this app gives you a native interface on top of whatever Scout produces in `~/Scout/`:

- **Today** — what's running, what's next, recent runs, and whether anything needs you.
- **Health** — whether runs, sign-in and connected tools are working, with one fix per problem, every run's cost and status, and a usage heatmap.
- **Action Items** — today's to-do list rendered from the daily markdown file, with inline comments and deep links to Linear / GitHub PRs / Slack threads.
- **Agent handoff** — copy one or several action items as full context, concise text, or a Markdown checklist, or launch directly in Claude Code or Claude Desktop.
- **Schedules** — full CRUD editor for `~/Scout/.scout-state/schedule.yaml`. One list with an edit form. Atomic saves via `scoutctl schedule validate --target` with mtime stale-check + header-comment preservation. Click a row to edit its time, weekdays, on-miss policy, cooldown, runner, etc.
- **Changes** — every change Scout made to its own instructions or scripts: what changed and why, how its test is going, the diff, and Undo. Governance changes (ones to what Scout may do on its own) wait there for your OK.
- **Lab** — follow Scout's research threads: each thread's question, what is understood, open questions, experiments and timeline. Approve or reject proposed threads, pause, resume, close or reopen them, comment, and veto or stop an experiment.
- **Knowledge Base** — browse the `~/Scout/knowledge-base` notes with backlinks and a graph view.
- **Menu-bar control** — see current status and upcoming runs, start a run, or open the full app from a compact panel.
- **Budget + notifications** — edit the daily budget and window from Settings, and get a macOS notification when a scheduled run fails or hits a rate limit.

## Install

**You need:** a Mac on macOS 15.7 or later and a paid Claude plan (Max recommended). No
Homebrew or Python needed — and you don't need Claude Code installed first;
onboarding offers to install it for you.

Starting with Scout 0.16, the app is the only step:

1. Download the latest `Scout-*.dmg` from [Releases](https://github.com/Raven-Scout/Scout/releases/latest), open it, and drag **Scout.app** into **Applications**. It's signed with a Developer ID and notarized by Apple, so it opens with a normal double-click.
2. Open it. Onboarding checks for Claude Code — if it's missing, Scout offers to open Terminal with Anthropic's installer and asks you to sign in — then installs `uv` and the Scout engine under `~/.local/share/scout`, registers it with Claude Code, and asks for your name, email and the connectors you want Scout to read ([claude.ai/settings/connectors](https://claude.ai/settings/connectors) — Slack is strongly recommended, since Scout's daily summary arrives as a Slack DM). It creates your vault (default `~/Scout`) and schedules the sessions.
3. **Configure.** Press ⌘, for Settings — see [First-run configuration](#first-run-configuration). Turning on **Launch Scout at login** is recommended.

That's the whole install. Updating the app updates the engine. Already have
Scout set up via `install.sh`, a Claude Code marketplace install, or a dev
checkout? The app adopts it as-is — it never modifies an install it didn't
create — and shows where it lives in Settings ▸ Engine.

Prefer the terminal, or running Scout without the app? The [plugin
README](../../plugin/README.md#install) covers `install.sh`, the no-app path.

## Requirements (for building from source)

- macOS 15.7 or newer (the app's deployment target).
- Xcode 26 or newer (for build + codesign): the macOS 15.7 deployment target needs an SDK of 15.7 or later.
- No pre-existing `~/Scout` vault is required — a Debug build runs the same
  onboarding as a release build, or adopts whatever engine/vault you already
  have, read-only.

## Build & run

```bash
open Scout.xcodeproj
# In Xcode: Product → Run (⌘R)
```

Or from the command line:

```bash
xcodebuild -scheme Scout -destination 'platform=macOS' build
xcodebuild -scheme Scout -destination 'platform=macOS' test
```

### Dev build vs. release build (running both side by side)

Debug and Release builds use **different bundle identifiers** on purpose, so you can keep the stable app from the DMG installed in `/Applications` and simultaneously run a development copy out of Xcode without either one clobbering the other.

| Config | Bundle ID | Display name | Where it lives |
| --- | --- | --- | --- |
| Release (DMG install) | `com.scout.Scout` | Scout | `/Applications/Scout.app` |
| Debug (Xcode ⌘R) | `com.scout.Scout.dev` | Scout Dev | `~/Library/Developer/Xcode/DerivedData/.../Debug/Scout.app` |

Because the bundle IDs differ, they have **separate `UserDefaults`, separate menu-bar icons, and separate "Launch at login" registrations**. They still read/write the same `~/Scout/` directory — that's the intended shared state, since your dev build should see your real Scout data.

Typical workflow: keep "Scout" running from `/Applications` all day, and spin up "Scout Dev" from Xcode whenever you want to try a change. Quit the dev copy when you're done; the stable app keeps running unaffected.

## First-run configuration

Cmd+, opens Settings. A few fields are worth filling in:

- **Launch Scout at login** — start the app automatically so it's watching your Scout instance all day.
- **Start in menu bar** — launch with the full window hidden and use Scout from its compact panel until you need the full window.
- **Scout folder** — read-only display of the vault the app uses: the folder you chose in onboarding, read from the engine pointer (`~/.local/state/scout/engine.json`); `~/Scout` only when there is no pointer yet.
- **Claude program** (Advanced) — **Use Default** finds it for you (`~/.local/bin`, Homebrew, then your login shell). Used by **Launch Claude**; **Open Claude Code in** picks the terminal.
- **Budget** — the daily budget, rolling window, skip threshold and failure backoff the scheduled runs are gated by (written to `~/Scout/scout-config.yaml`, same as `scoutctl budget set`).
- **Linear workspace** — your Linear workspace slug (e.g. `acme-co`). Used to build Linear URLs when you click a `[[PROJ-123]]` wikilink or deep link in an action item. Leave blank to open `linear.app` without a workspace.
- **Your name** — shown next to comments you add to action items. Defaults to `user`.
- **Notify on failed runs / rate-limit** — macOS notifications when a scheduled run fails, times out, or is rate-limited.
- **Usage count** — share a weekly count that this copy of Scout is in use: a random ID and the version, nothing else. Off unless you turn it on.

## Updates

From v0.16.0 the app updates itself through [Sparkle](https://sparkle-project.org). Use **Scout → Check for Updates…** at any time; Scout also checks every hour, and when a new version is ready it shows a banner at the top of every page, sends one macOS notification, and badges **Settings ▸ Updates**. Click **Update now** on the banner, or the notification, to see what's new and install it. While an update waits for you, Scout doesn't check again until you install, skip or close it. Debug builds never check for updates.

Which mechanism updates what:

- **Scout.app** updates through Sparkle, as above.
- **The engine Scout.app manages** (the one onboarding installs under `~/.local/share/scout`) is installed and upgraded by Scout.app itself: updating the app updates the engine.
- **Engines Scout.app doesn't manage** (`install.sh`, a Claude Code marketplace install, a dev checkout) get the plugin row in **Settings ▸ Updates**. It shows installed → latest and copies `/scout-update` for you to run in Claude Code. Managed engines don't show the row.

To test a release candidate, point an installed build at the candidate's appcast:

```bash
open -a /path/to/Scout.app --env SCOUT_APPCAST_URL=https://github.com/Raven-Scout/Scout/releases/download/vX.Y.Z-rc.N/appcast.xml
```

The Sparkle signing and appcast steps live in [`scripts/sparkle-release.sh`](scripts/sparkle-release.sh); see [Cutting a release](#cutting-a-release) for the release flow.

## Repo layout

```
Scout/                 # main target source
  ActionItems/         # parser, writer, views for daily action-items markdown
  Assets.xcassets/     # app icon + asset catalog
  Changes/             # Changes tab: change cards, needs-OK strip, engagement trend, consent
  ControlCenter/       # sessions dashboard, upcoming-runs strip, on-battery banner
  Engine/              # managed engine install/upgrade, Claude Code sign-in, connectors
  Health/              # Health page: cards, machinery status, run history
  Help/                # Doctor, diagnostics export, help commands
  KnowledgeBase/       # KB browser: note view, backlinks, graph
  Lab/                 # Lab tab: research threads, read and written through `scoutctl lab`
  Models/              # shared types (Run, Slot, UpcomingRun, Schedule, …)
  Onboarding/          # first-run setup + engine upgrade sheet
  Profile/             # display profile model, codec, service
  Resources/           # bundled fonts + connector/uv snapshots
  Schedules/           # master/detail editor for ~/Scout/.scout-state/schedule.yaml
  Services/            # file watcher, git, launchctl, plist I/O, ScheduleEditService
  Sessions/            # session index, handoff, resume, formatting
  Shell/               # AppState, sidebar, main window, settings, menu bar
  Utilities/           # DesignSystem (DS namespace) + helpers
ScoutTests/            # unit + integration tests
changelog.d/           # changelog fragments, assembled at release
design/                # app icon source
scripts/               # build, coverage + release scripts
```

## Development

Tests run from the command line:

```bash
xcodebuild test -scheme Scout -destination 'platform=macOS'
```

Or a specific suite:

```bash
xcodebuild test -scheme Scout -destination 'platform=macOS' \
  -only-testing:ScoutTests/ScheduleEditServiceTests
```

The `ScoutTests/Fixtures/` directory holds synthetic plists, logs, and action-items files used by the suite. Nothing in them references a real person or incident.

## Cutting a release

Maintainers: releases are cut from the repo root with one script, which builds the app with the plugin
bundled from the same commit, signs and notarizes it, and publishes one `vX.Y.Z` release:

```bash
scripts/release.sh prepare            # opens the release PR (auto-picks patch/minor)
scripts/release.sh finalize v0.16.0   # after the PR merges
scripts/release.sh finalize v0.16.0 --allow-failed-ci "<reason>"   # only for a known flaky CI failure
scripts/release.sh rc v0.16.0-rc.1    # a pre-release, cut from release/v0.16.0 after prepare
SKIP_NOTARIZE=1 SKIP_RELEASE=1 scripts/release.sh rc v0.16.0-rc.1   # dry run on the local release branch; publishes nothing
```

`finalize` and `rc` publish only a commit CI passed on: they wait for `plugin-test`, `contract`,
`plugin-lint` and `app-ci` to finish on it (up to 60 minutes) and refuse if one failed, didn't run
to the end (cancelled, never started), or GitHub can't be asked. `--allow-failed-ci` covers only
tests that ran and failed, and its reason goes into the release notes. A dry run (`SKIP_RELEASE=1`)
doesn't check. Each workflow is judged by its jobs, not its run's conclusion: its required check
(the aggregate job of the same name) and every other job except the non-blocking ones
`ADVISORY_JOBS` in `plugin/engine/scout/scripts/release_ci.py` names, such as app-ci's Xcode 27 leg.

The script calls [`scripts/sparkle-release.sh`](scripts/sparkle-release.sh) to sign Sparkle's nested helpers and to generate and sign the appcast ([Raven-Scout/Scout#317](https://github.com/Raven-Scout/Scout/pull/317)). The older app-only `scripts/release-app.sh` refuses any build that embeds Sparkle, so use the root script.

## Relationship to the plugin

The plugin writes; the app reads (and occasionally writes back via `scoutctl` for action-item comments and schedule edits). The plugin owns:

- Schedule definition at `~/Scout/.scout-state/schedule.yaml` (10 default slots — briefings, consolidations, dreaming, research). The dispatcher fires every 5 minutes via the single `com.scout.schedule-tick.plist` launchd agent.
- Heartbeat agent `com.scout.heartbeat.plist`, which starts extra dreaming or research runs when the budget allows.
- Daily action-items markdown at `~/Scout/action-items/action-items-YYYY-MM-DD.md`.
- Session logs at `~/Scout/.scout-logs/*.jsonl` (connector calls, schedule events, session tokens).
- Usage tracking at `~/Scout/.scout-logs/usage-tracker.jsonl`.
- Commit history in `~/Scout/.git`.

The app is a pure consumer of all of the above, plus:

- Reads upcoming slots via `scoutctl schedule list-upcoming --json` (every 60s) for the Control Center strip.
- Reads + writes `~/Scout/.scout-state/schedule.yaml` via `scoutctl schedule list --json` and atomic-rename writes validated by `scoutctl schedule validate --target` from the Schedules tab editor.
- Saves comment edits via the plugin's action-items writer.
- Triggers a slot manually via `scoutctl schedule fire-now <slot-key>` (**Run now** on Today and in the menu-bar panel).

If there is no engine or vault yet, the app opens onboarding, which sets both up.

## License & legal

This app is open-source under the [MIT License](../../LICENSE).

Scout is local-first and collects no data of its own — the macOS app only reads and writes files in your local `~/Scout/` folder. See the project's shared legal documents:

- **Privacy Policy** — https://raven-scout.github.io/Scout/privacy.html
- **Terms of Use** — https://raven-scout.github.io/Scout/terms.html
- **[Security Policy](https://github.com/Raven-Scout/.github/blob/main/SECURITY.md)** · **[Code of Conduct](https://github.com/Raven-Scout/.github/blob/main/CODE_OF_CONDUCT.md)**

Scout is an independent project, not affiliated with Anthropic, Microsoft, or any other company.
