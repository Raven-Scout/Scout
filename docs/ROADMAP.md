# Roadmap

What is being worked on in Scout and what comes next, for the engine, the plugin and the Mac app.
Checked against `main` and the open issues on 2026-12-22, after v0.18.39.

The [open issues](https://github.com/Raven-Scout/Scout/issues) hold the detail, and they win where this page
differs. There are no dates here, and the order within a section isn't a ranking.

## In progress

- **Runs that recover by themselves.** One judgement of why a run failed, a retry only where it can help, and
  picking up a run that died midway ([#937](https://github.com/Raven-Scout/Scout/issues/937),
  [#1181](https://github.com/Raven-Scout/Scout/issues/1181)). A Claude sign-in that holds up unattended
  ([#893](https://github.com/Raven-Scout/Scout/issues/893), partly shipped:
  [design](superpowers/specs/2026-12-08-run-login-connectors-design.md)).
- **Runs that carry less.** Each run now records which instructions it was given. Next is measuring how much of them
  a run uses, then giving it only that part ([#930](https://github.com/Raven-Scout/Scout/issues/930)), and keeping the
  rules from only ever growing ([#931](https://github.com/Raven-Scout/Scout/issues/931)).
- **The run sandbox as the main guard on notes.** The work moves from judging shell commands to the sandbox and the
  run broker ([decision in #932](https://github.com/Raven-Scout/Scout/issues/932)). A design for a Linux sandbox is
  in review ([#1205](https://github.com/Raven-Scout/Scout/pull/1205)).
- **Other agent CLIs.** Antigravity, Codex and Gemini CLI have adapters, and every run on them is refused until its
  checks pass ([what was checked](runtimes.md)). A model server on your own machine is a draft
  ([#1032](https://github.com/Raven-Scout/Scout/pull/1032)).
- **Agents you connect.** Accepting or rejecting their research in the app
  ([#1178](https://github.com/Raven-Scout/Scout/pull/1178)), then managing the agents themselves in Settings
  ([#897](https://github.com/Raven-Scout/Scout/issues/897)).
- **A new vault layout and an app redesign**, on the `de-scout-next` branch and not on `main` yet: the layout
  ([#832](https://github.com/Raven-Scout/Scout/pull/832)), a Daily Briefing page and Meetings
  ([#1072](https://github.com/Raven-Scout/Scout/pull/1072)), and questions a run can ask you
  ([#1086](https://github.com/Raven-Scout/Scout/pull/1086)).

## Next

- **Setup without a terminal** ([#296](https://github.com/Raven-Scout/Scout/issues/296)). A test on a clean macOS
  account ([#357](https://github.com/Raven-Scout/Scout/issues/357)), then custom connectors in app setup
  ([#321](https://github.com/Raven-Scout/Scout/issues/321)). Also: look up the Slack member ID, link to claude.ai's
  connector settings, offer the wake schedule, and say which Claude plan is needed.
- **Budget in the app.** Show today's spend against the daily budget again, and offer to raise the budget when a run
  is skipped for it ([#291](https://github.com/Raven-Scout/Scout/issues/291)).
- **Ask from any page.** A prompt field that starts Claude in the Scout folder
  ([#293](https://github.com/Raven-Scout/Scout/issues/293)).
- **Meetings.** A template for a meeting's home file, a link from the knowledge base index, and a rule for meetings
  that have stopped ([#169](https://github.com/Raven-Scout/Scout/issues/169)).
- **Evals.** Cover `scout-ask` and the interactive commands, knowledge questions, and how a run reports its own
  health ([#196](https://github.com/Raven-Scout/Scout/issues/196)).
- **Engine upkeep** from the [December audit](https://github.com/Raven-Scout/Scout/issues/948). Split `cli.py` once
  the vault layout lands ([#942](https://github.com/Raven-Scout/Scout/issues/942)), one driver for every kind of run
  ([#935](https://github.com/Raven-Scout/Scout/issues/935)), typed config
  ([#943](https://github.com/Raven-Scout/Scout/issues/943)), and shorter CI
  ([#933](https://github.com/Raven-Scout/Scout/issues/933)).
- **Smaller items.** The test suite out of `plugin/` ([#858](https://github.com/Raven-Scout/Scout/issues/858)),
  refused calls shown in Health ([#618](https://github.com/Raven-Scout/Scout/issues/618)), hosted vaults
  ([#1156](https://github.com/Raven-Scout/Scout/issues/1156)), and notarizing a release with the screen locked
  ([#441](https://github.com/Raven-Scout/Scout/issues/441)).

## Needs a decision

- **Claude inside the app.** An assistant for all of Scout ([#283](https://github.com/Raven-Scout/Scout/issues/283)),
  an embedded terminal, and watching a run live should share one design, which isn't written yet
  ([#284](https://github.com/Raven-Scout/Scout/issues/284)).
- **Topics in Action Items.** Whether a topic view should return, and live pull request status
  ([#340](https://github.com/Raven-Scout/Scout/issues/340)).
- **The terminal UI.** Whether it stays supported ([#947](https://github.com/Raven-Scout/Scout/issues/947)). Opening
  a session from it on Linux ([#1134](https://github.com/Raven-Scout/Scout/issues/1134)) assumes it does.
- **Claude Code's own install and sign-in.** Whether app setup may hand these to Terminal
  ([#296](https://github.com/Raven-Scout/Scout/issues/296)).

## Later

- Run research in its own worktree, if measuring shows it holds up other runs
  ([#1180](https://github.com/Raven-Scout/Scout/issues/1180)).
- Mark one line of an action item for Scout ([#186](https://github.com/Raven-Scout/Scout/issues/186)).
- Two app clean-ups with no issue yet: read the usage log off the main thread (`UsageTrackerService`), and split up
  what `AppState` sets up at launch.

## Not planned

- Starting a run on one Wishlist or Research item ([#285](https://github.com/Raven-Scout/Scout/issues/285)). The
  Changes tab and the Lab replaced those tabs.
- An app button that sends a local change upstream ([#287](https://github.com/Raven-Scout/Scout/issues/287)).
  `scoutctl engine promote` does it.
- Grouping in Action Items ([#290](https://github.com/Raven-Scout/Scout/issues/290)).

## Elsewhere

- **To help:** issues labelled
  [help wanted](https://github.com/Raven-Scout/Scout/issues?q=is%3Aissue+is%3Aopen+label%3A%22help+wanted%22), and
  [CONTRIBUTING.md](../CONTRIBUTING.md).
- **Designs and plans**, with what shipped of each: [superpowers/README.md](superpowers/README.md).
- **Older app ideas**, not checked for this page: [the macOS backlog](../apps/macos/BACKLOG.md).
- **What this page replaced:** the
  [June app plan](https://github.com/Raven-Scout/Scout/blob/f9c8486143f682b323f886e07e4b12dfcc75b95a/docs/ROADMAP.md) and the
  [May feature list](https://github.com/Raven-Scout/Scout/blob/f9c8486143f682b323f886e07e4b12dfcc75b95a/docs/feature-roadmap.md) (F-1 to F-4).
