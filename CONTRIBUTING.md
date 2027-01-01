# Contributing to Scout

Thanks for helping with Scout. The detailed working notes live in the
`CLAUDE.md` files linked below.

Questions about setup, rough ideas, and showing what you built belong in
[Discussions](https://github.com/Raven-Scout/Scout/discussions) (setup help:
[Q&A](https://github.com/Raven-Scout/Scout/discussions/categories/q-a)).
Bugs and concrete feature requests belong in
[Issues](https://github.com/Raven-Scout/Scout/issues). If you'd like to take
an issue, comment on it first so nobody duplicates the work.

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

## Run only the tests your change affects

CI runs the full matrix and is the gate. Locally, run the tests for what
you touched:

```bash
# Engine (from plugin/engine)
uv venv --python 3.12 && uv pip install -e ".[dev]"
.venv/bin/pytest tests/unit/test_<area>.py               # the tests for what you touched
.venv/bin/ruff check scout tests && .venv/bin/ruff format --check scout tests
.venv/bin/mypy scout
.venv/bin/python -m scout.scripts.versioning check      # one version across every file

# App (from apps/macos; needs Xcode 26 or newer)
xcodebuild test -scheme Scout -destination 'platform=macOS' -only-testing:ScoutTests/<SuiteName>
```

`scripts/affected-tests.py [BASE]` prints the engine test files a change
can reach (relative to `plugin/engine`), or `tests/` when it can't be sure.
Its `--heuristic` mode is a quick loop, never the last check.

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
  `X.Y.Z`, tagged `vX.Y.Z` and cut with `scripts/release.sh`. `versioning
  check` (CI: `plugin-lint` and `contract`) fails on drift. Never create
  `app/v*` or `plugin/v*` tags.
- **Contract artifacts are generated, never hand-edited.** Never edit a
  `*.snapshot.json` or a generated contract fixture by hand; the steps are
  in [`CLAUDE.md`](CLAUDE.md).
- **`.claude-plugin/marketplace.json` lives at the repo root** and pins the
  plugin to the `stable` branch. Everything the plugin needs at runtime
  must stay under `plugin/`.
- **A new behavioural rule in `plugin/phases/`** should come with an eval
  seed; the PR template asks.

## Cutting a release

<details>
<summary><b>For maintainers: cutting a release</b></summary>

<br>

Every release is one GitHub release tagged `vX.Y.Z`, cut with `scripts/release.sh prepare` and then `finalize`.
Publishing it fast-forwards the `stable` branch, which marketplace installs read. Release candidates
(`vX.Y.Z-rc.N`, cut with `rc` from `release/vX.Y.Z`) never move it. The earlier `plugin/vX.Y.Z` and `app/vX.Y.Z` tags
are history.

Before merging the release PR, the maintainer runs these locally on their own Claude login. CI never runs them,
because they spend model usage. `release.sh prepare` prints each step.

1. **KB-writing gate (blocking).** `plugin/scripts/eval.sh kb-gate` runs one consolidation session (Sonnet; `--opus`
   for Opus) on a throwaway copy of a synthetic vault, feeds it a day of new signals about one project, and fails if
   the run broke the project's front page:
   - `kb structure` no longer shows the folder ✓;
   - the front page grew by more than 512 bytes (`--max-growth N`);
   - the new facts didn't land in the project's `knowledge/` notes, cited to a URL or to an existing source or
     meeting note;
   - the front page gained narration, a dated or "update" bullet, a new paragraph, or a bullet over the 300-character
     cap.

   Exit 0 is a pass, 1 a fail, 2 a run that couldn't be scored, 3 a void run: the session had a call refused and
   then did nothing (no commit, no file written), so rerun it; it is not a verdict on the release, and the report's
   `void` lists the refused calls. Paste the JSON report it prints (also saved as
   `kb-gate-report.json` in the result dir) into the release PR, check that the commit it names is the release
   branch's head, and don't merge on a fail. `plugin/scripts/eval.sh kb-score <result dir>/vault` re-scores a kept run
   without starting a session.
2. **Agent-behaviour eval (a reminder, not a gate).** `plugin/scripts/eval.sh run <scenarios>`, or
   `plugin/scripts/eval.sh compare <scenarios> --base <last tag>` when `plugin/phases/` changed. Paste the summary
   into the release PR. On a minor release (`X.Y.0`), also re-baseline: `plugin/scripts/eval.sh baseline record
   --many` writes `plugin/engine/tests/eval/baselines/vX.Y.json` and compares it with the previous minor release's.
   Commit the file and paste the comparison into the release PR. See
   [`plugin/engine/tests/eval/README.md`](plugin/engine/tests/eval/README.md).
3. **Headless self-update rehearsal (not a gate).** The **e2e-self-update** workflow starts by itself on every push to
   `release/vX.Y.Z`: in a throwaway Linux container, the last release updates itself to the branch. Its `e2e` check
   shows on the release PR, which has a checkbox for it. To run it locally:
   `scripts/e2e/self-update/run.sh --from <last tag> --to release/vX.Y.Z`. See
   [`scripts/e2e/self-update/README.md`](scripts/e2e/self-update/README.md).

</details>

## Conduct and license

By contributing, you agree to the
[code of conduct](https://github.com/Raven-Scout/.github/blob/main/CODE_OF_CONDUCT.md).
Scout is [MIT licensed](LICENSE).
