# GitHub settings to verify

Every Scout install follows the `stable` branch of this repository (root
`.claude-plugin/marketplace.json`), and the app's updates and Agnes's checkouts
follow the `vX.Y.Z` tags. Whoever can move `stable` or create a `v*` tag ships
code to every user. The workflow files can only limit what *their own* jobs may
do: **any branch pushed to this repository can add a workflow that asks for
`permissions: contents: write`, and GitHub grants it** whatever the default
token setting says. The default only applies to workflows that don't ask. So the
protection for `stable` and the tags has to come from rulesets, not from the
workflows.

This page lists what to check in the repository's and the organisation's
settings. None of it is changed by any script or workflow here; it is the
maintainer's call. "Observed" is what read-only `gh api` calls returned on
2026-11-28 (the org-level endpoints need `admin:org`, so those weren't read).

## 1. Default workflow permissions: read-only

*Settings ▸ Actions ▸ General ▸ Workflow permissions* (repository), and the same
page under the organisation's settings.

- **Want:** "Read repository contents and packages permissions", and "Allow
  GitHub Actions to create and approve pull requests" off.
- **Observed (repo):** `default_workflow_permissions: read`,
  `can_approve_pull_request_reviews: false`. Good.
- **Org:** not readable without `admin:org`. Check that it is also read-only, so
  a new repository in the org starts that way.

Every workflow in `.github/workflows/` also sets `permissions: contents: read` at
the top, so they stay read-only even if the default is flipped. The jobs that
write are listed in [Write scopes in the workflows](#write-scopes-in-the-workflows).

## 2. `stable`: only the release may move it

*Settings ▸ Rules ▸ Rulesets ▸ stable*.

- **Want:** target `refs/heads/stable`; rules **Restrict deletions**, **Block
  force pushes** and **Restrict updates**, with the bypass list holding only the
  people who run `scripts/release.sh finalize`. A ruleset's bypass list takes
  roles, teams and apps, not single users, so that is the Repository admin role
  or a small release team.
- **Observed:** active; rules `deletion` and `non_fast_forward`; bypass list
  empty. **There is no `update` rule**, so anyone with write access, and any
  workflow that asks for `contents: write`, can fast-forward `stable` onto a
  commit of their own. That is the gap the 2026-11-28 review (#837) found.
- `finalize` moves `stable` with a plain `git push origin <sha>:refs/heads/stable`
  from the maintainer's machine, so the person running it must be on the bypass
  list once updates are restricted. The token GitHub gives a workflow
  (`github-actions[bot]`) must not be.

## 3. `main`: pull requests and the four required checks

*Settings ▸ Rules ▸ Rulesets ▸ main*.

- **Want:** target the default branch; **Restrict deletions**, **Block force
  pushes**, **Require a pull request before merging**, and **Require status
  checks to pass** with `app-ci`, `plugin-test`, `plugin-lint` and `contract`;
  bypass list empty or the maintainers only.
- **Observed:** active; `deletion`, `non_fast_forward`, `pull_request` (0
  approvals, code-owner review required), `required_status_checks` with exactly
  those four; bypass list empty. Good: a workflow token can't push to `main`
  directly, since every change needs a pull request.
- Optional: **Require branches to be up to date** (`strict`) is off. The
  release flow and the merge habits here assume it is off; leave it unless that
  changes.

## 4. Tags: `v*`, and the legacy `plugin/v*` and `app/v*`

*Settings ▸ Rules ▸ Rulesets ▸ New tag ruleset*. (The old "Protected tags" page
is retired; tag rules are rulesets now.)

- **Want:** a tag ruleset on `refs/tags/v*`, `refs/tags/plugin/v*` and
  `refs/tags/app/v*` (`v*` covers the `vX.Y.Z-rc.N` candidates too) with
  **Restrict creations**, **Restrict updates** and
  **Restrict deletions**, bypass list the release maintainers only.
- **Observed:** no ruleset targets tags (`gh api repos/Raven-Scout/Scout/rulesets`
  lists two, both branch rulesets). Anyone with write access, or a workflow that
  asks for `contents: write`, can create a `vX.Y.Z` tag. No workflow here runs
  on a pushed tag any more: `release-plugin.yml`, which published a release for
  a pushed `plugin/v*` tag with `contents: write`, was retired (no `plugin/v*`
  tag had been cut since v0.16.0).
- `release.sh finalize` creates the tag through `gh release create --target`, as
  the person running it, so that person needs the bypass, as for `stable`.

## 5. Fork pull requests need approval before their workflows run

*Settings ▸ Actions ▸ General ▸ Approval for running fork pull request
workflows from contributors*.

- **Want:** "Require approval for all external contributors". The repository is
  public; a fork PR's workflows get a read-only token and no secrets either way,
  but they do spend the org's five free macOS runners.
- **Observed:** `approval_policy: first_time_contributors`: someone whose first
  PR was merged runs CI without approval from then on. Acceptable; tighten it if
  runner time becomes a problem.

## 6. Who can push branches (including `scout/*` and `claude/*`)

Any collaborator with the **Write** role can push any branch except those a
ruleset covers, and a pushed branch can carry a new workflow that runs on
`push` with whatever permissions it asks for (and any repository secrets it
names; there are none in this repository's workflows today, keep it that way or
put them in an environment, see below).

- **Check:** *Settings ▸ Collaborators and teams*: everyone with Write or
  higher still needs it. Prefer Triage/Read for people who only review.
- If agent branches (`claude/*`, `scout/*`) should be the only thing some
  accounts push, a branch ruleset with **Restrict creations** on everything else
  (bypass: maintainers) does that; it is not set up today.
- **Secrets:** if a workflow ever needs one (signing, notarisation), put it in an
  *environment* with required reviewers and a deployment-branch rule (`main`,
  `release/*`), never as a plain repository secret any pushed workflow can read.

## 7. Actions allowed, and SHA pinning

*Settings ▸ Actions ▸ General ▸ Actions permissions*.

- **Observed:** `allowed_actions: all`, `sha_pinning_required: false`.
- **Want:** "Allow Raven-Scout, and select non-Raven-Scout, actions": GitHub's
  own actions plus `astral-sh/setup-uv`, the only third-party action in use. And
  turn on **Require actions to be pinned to a full-length commit SHA**: every
  `uses:` in `.github/workflows/` is pinned since this page was added.

## 8. Keeping the pins current, and linting the workflows

Nothing here is a setting to change; it records how the pins from §7 are kept
up to date and checked.

- **Pin updates: Dependabot, `github-actions` only** (`.github/dependabot.yml`).
  Monthly, every action in **one grouped PR**, **at most one open** at a time,
  and a **14-day cooldown** so a version is two weeks old before it is
  proposed. Dependabot moves the SHA and its `# vX.Y.Z` comment together.
  - Why not a manual bump: SHA pins never move on their own, so without a bot
    they go stale silently and security fixes in `actions/checkout`,
    `upload-artifact` or `setup-uv` never arrive. Why so throttled: a PR that
    touches `app-ci.yml` runs app-ci on one of the org's five free macOS runners,
    so per-action PRs, or several open at once, would queue the real PRs.
  - A Dependabot PR is reviewed and merged like any other; it gets a read-only
    token and no secrets, and the release rule (nothing merges to `main` while a
    release PR is open) applies to it too.
  - Not covered: the two tool downloads in `workflow-lint.yml` (below) are
    bumped by hand (the steps are in its comment); Python and Swift
    dependencies are out of scope here.
  - To turn it off: delete `.github/dependabot.yml`.
- **Workflow lint: `workflow-lint.yml`, not a required check.** On a PR or push
  to `main` that touches `.github/workflows/`, `dependabot.yml` or the two
  linters' configs, one ubuntu job runs
  [actionlint](https://github.com/rhysd/actionlint) (syntax, expressions,
  shellcheck of every `run:`) and [zizmor](https://github.com/zizmorcore/zizmor)
  (security audits, default persona). Both are release binaries pinned by
  SHA-256; the job's token is `contents: read`, checkout persists no
  credentials, and zizmor runs `--offline`, so its token-backed audits
  (impostor commits, known-vulnerable actions) are skipped.
  - Waivers live in `.github/actionlint.yaml` and `.github/zizmor.yml`, each
    with its reason: the `xcode-27` runner label (a GitHub preview image
    actionlint doesn't know), SC2010 in app-ci's "Select newest Xcode", and
    `dangerous-triggers` on `rerun-unacquired.yml` (it never checks out or runs
    the triggering run's code).
  - **Making it required** (adding `workflow-lint` to the `main` ruleset's
    checks, §3) is the maintainer's call. It would first need its `paths:`
    filters replaced by a `changes` job like the other four (ruling R30), or
    the check stays "Pending" on PRs that don't touch workflows.

## Write scopes in the workflows

Every workflow starts with `permissions: contents: read`. One job asks for more:

| Workflow | Job | Scope | Why |
|---|---|---|---|
| `rerun-unacquired.yml` | `rerun` | `actions: write`, `checks: read` | `gh run rerun --failed` on an app-ci / plugin-test run GitHub left without a runner; reading the job's annotations is how it tells. Runs main's copy of the workflow and script only (`workflow_run`). |

`scripts/release.sh` (`prepare`, `rc`, `finalize`) runs on the maintainer's
machine with their own `gh` login; no workflow creates the `vX.Y.Z` tags,
publishes those releases or moves `stable`.
