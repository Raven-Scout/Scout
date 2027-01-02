# Contributing to Scout

Thanks for helping with Scout. This page is the short version; the detailed
working notes live in the `CLAUDE.md` files linked below, and the
[README's contributor section](README.md#for-ai-agents-and-contributors) has
the full picture.

Questions about setup, rough ideas, and showing what you built belong in
[Discussions](https://github.com/Raven-Scout/Scout/discussions) (setup help:
[Q&A](https://github.com/Raven-Scout/Scout/discussions/categories/q-a)).
Bugs and concrete feature requests belong in
[Issues](https://github.com/Raven-Scout/Scout/issues). If you'd like to take
an issue, comment on it first so nobody duplicates the work. Stuck halfway
through a change? Open the pull request as a draft and ask there.

New here? Look for
[good first issues](https://github.com/Raven-Scout/Scout/issues?q=is%3Aissue+is%3Aopen+label%3A%22good+first+issue%22),
and for something larger,
[help wanted](https://github.com/Raven-Scout/Scout/issues?q=is%3Aissue+is%3Aopen+label%3A%22help+wanted%22).

## Which folder owns what

This repo ships two artifacts from one version. Work in the subtree that
owns your change, and read that subtree's `CLAUDE.md` first: they use
different languages, test runners and release steps. The root
[`CLAUDE.md`](CLAUDE.md) holds the rules that span both.

| Path | What it is | Read first |
|---|---|---|
| [`plugin/`](plugin) | Claude Code plugin: commands, skills, hooks, phase modules, templates | [`plugin/CLAUDE.md`](plugin/CLAUDE.md) |
| [`plugin/engine/`](plugin/engine) | The `scoutctl` engine (Python 3.11+) | [`plugin/CLAUDE.md`](plugin/CLAUDE.md) |
| [`apps/macos/`](apps/macos) | Scout.app, the menu-bar app (Swift, SwiftUI) | [`apps/macos/CLAUDE.md`](apps/macos/CLAUDE.md) |
| [`docs/`](docs) | The website, architecture, specs and plans | [`docs/README.md`](docs/README.md) |
| [`scripts/`](scripts) | `release.sh` and the self-update e2e harness | [`scripts/e2e/self-update/README.md`](scripts/e2e/self-update/README.md) |

A change that spans both subtrees lands as one commit, with `contract.yml`
as the gate.

## From a fresh clone to a pull request

You need git and [uv](https://docs.astral.sh/uv/), on macOS or Linux. The
engine, the plugin's text files and the docs need no Mac, no Claude account
and no installed Scout. Only the app needs a Mac with Xcode 26 or newer.
On Windows, work inside WSL: the engine and its tests need a Unix system.

1. **Fork and clone**, then add this repo as `upstream` so your checks compare
   with its `main`:

   ```bash
   git clone https://github.com/<you>/Scout.git && cd Scout
   git remote add upstream https://github.com/Raven-Scout/Scout.git
   git fetch upstream && git switch -c fix-something upstream/main
   ```

2. **Check that everything works before you change anything.** This also
   builds the Python environment in `plugin/engine/.venv`:

   ```bash
   scripts/check.py --setup
   ```

3. **Make the change, with a test.** Engine tests are in
   `plugin/engine/tests/unit/`, named after the module or command. While you
   work, run one file:

   ```bash
   cd plugin/engine && .venv/bin/pytest tests/unit/test_<area>.py
   ```

4. **Check it**, from the repo root:

   ```bash
   scripts/check.py          # about a minute or two
   scripts/check.py --fix    # the same, after fixing import order and formatting
   ```

   It runs the linters CI runs, then the tests that import or name what you
   changed, and ends with a list of what to fix. It can miss a test that
   reaches your change some other way: CI runs them all.

5. **Open the pull request** and leave "Allow edits by maintainers" ticked, so
   we can fix a small thing for you instead of asking. On your first one,
   GitHub holds the checks until a maintainer approves them, so no checks for a
   while is normal.

Working on something bigger, or on the app:

- `scripts/affected-tests.py [BASE]` lists every engine test a change can
  reach, which is often all of them. The whole suite takes about half an hour
  on a laptop: from `plugin/engine`,
  `.venv/bin/pytest tests/ -n auto -m "not perf"`. Keep it in the foreground:
  in the background, the tests that press Ctrl-C fail or hang. With an old git,
  such as the 2.43.0 that Ubuntu 24.04 comes with, about 220 tests fail with
  "this git is older than the 2024 fixes"; git 2.45.1 or newer is fine. A few
  more skip or fail without zsh, ripgrep, bubblewrap and `ssh-keygen`. CI runs
  them all, so a failure your change can't have caused needn't stop you.
- The app's tests, from `apps/macos`:
  `xcodebuild test -scheme Scout -destination 'platform=macOS' -only-testing:ScoutTests/<SuiteName>`

## Try your change on made-up data

Don't try a change on your own notes. Build a small vault of invented people
and projects, and point your copy of `scoutctl` at it:

```bash
docs/demo/build-demo-vault.sh /tmp/scout-demo
export SCOUT_DATA_DIR=/tmp/scout-demo
SCOUTCTL="$PWD/plugin/engine/.venv/bin/scoutctl"
cd /tmp/scout-demo                 # kb commands read the vault you are in
"$SCOUTCTL" action-items list
"$SCOUTCTL" kb search launch
```

It schedules nothing and starts no Claude session. `git diff` in that folder
shows what a command changed.

## Add a connector, a skill or an instruction

[Extending Scout](docs/extending.md) lists the files each one takes. Most
tools need no code: `/scout-connect` adds any tool you have connected to
Claude Code to your own Scout.

## Changelog fragments

A PR never edits a `CHANGELOG.md`. A user-visible change adds one fragment
file per section it has entries in:

- `plugin/changelog.d/<branch-slug>.<section>.md` for the plugin and engine
- `apps/macos/changelog.d/<branch-slug>.<section>.md` for the app

`<branch-slug>` is your branch name after its last `/`; `<section>` is one
of `added`, `changed`, `fixed`, `removed`, `security`, `deprecated`,
`performance`, `documentation` or `upgrade-notes`. The content is the entry
exactly as it would read in the CHANGELOG: `- ` bullets, no headings. The
full format is in [`plugin/changelog.d/README.md`](plugin/changelog.d/README.md).
There is no `## [Unreleased]` section; never add one.

## This repo is public

Fixtures and examples use the shared stand-ins (`Alex`, `Priya`, `Sam`,
`PROJ-1234`, `example-org/<repo>`), never real people, companies or
identifiers. Keep real names, vault content and credentials out of code,
tests, commits and PR descriptions.

## Rules that break things when ignored

- **One version, one tag, one release.** The app and the plugin share one
  `X.Y.Z`, tagged `vX.Y.Z` and cut with `scripts/release.sh`. Never create
  `app/v*` or `plugin/v*` tags.
- **Contract artifacts are generated, never hand-edited.** Never edit a
  `*.snapshot.json` or a generated contract fixture by hand; the steps are
  in [`CLAUDE.md`](CLAUDE.md).
- **`.claude-plugin/marketplace.json` lives at the repo root** and pins the
  plugin to the `stable` branch. Everything the plugin needs at runtime
  must stay under `plugin/`.
- **A new behavioural rule in `plugin/phases/`** should come with an eval
  seed; the PR template asks.

By contributing, you agree to the
[code of conduct](https://github.com/Raven-Scout/.github/blob/main/CODE_OF_CONDUCT.md).
Scout is [MIT licensed](LICENSE).
