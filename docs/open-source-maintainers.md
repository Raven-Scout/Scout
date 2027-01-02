# Scout for open source maintainers

For someone who looks after projects on GitHub. It needs one sign-in, the [GitHub CLI](https://cli.github.com)'s
(`gh auth login`), and lists the pull requests and issues whose next move is yours.

## See your list now

Nothing to set up, no Claude account, nothing written anywhere. With [`uv`](https://docs.astral.sh/uv/):

```bash
uvx --from 'git+https://github.com/Raven-Scout/Scout@stable#subdirectory=plugin/engine' \
  scoutctl github waiting --repo owner/name
```

Repeat `--repo` for more projects. Without it, Scout looks at up to ten public repositories you can merge in, the most
recently pushed first. If Scout is installed, `scoutctl github waiting` is enough: it uses the repositories you gave at
setup.

An invented example:

```
4 things wait on you in 1 repository.

They answered; your turn again
  example-org/widgets#212  Keep column order when exporting
      sam, last active 2 days ago
      https://github.com/example-org/widgets/pull/212

Approved and not merged
  example-org/widgets#205  Fix the date picker on Safari
      by riley; priya approved 4 days ago (a check fails)
      https://github.com/example-org/widgets/pull/205

No first reply yet
  example-org/widgets#219  Add a dark theme
      jo, first time here, opened 6 days ago (its checks wait for a maintainer to let them run)
      https://github.com/example-org/widgets/pull/219
  example-org/widgets#220  Export fails on an empty table
      kim, opened 26 hours ago
      https://github.com/example-org/widgets/issues/220

Stuck: quiet for 14 days or more since the project's last word (nudge, or close?)
  example-org/widgets#180  Support right-to-left text
      by lee; alex wrote last, 31 days ago
      https://github.com/example-org/widgets/pull/180

Not listed: 3 with another maintainer, 2 in draft, 9 opened by bots, 14 with no activity in the window.
```

## How it decides

By who moved last, never by what anyone wrote. GitHub's own [pull request page](https://github.com/pulls) lists the pull
requests you are involved in. This also finds the ones nobody has answered, and issues.

| On the list | When |
|---|---|
| Your review was asked for | You are named as a reviewer. A request to a team doesn't count. |
| They answered; your turn again | The contributor pushed or wrote after the project's last word. |
| Approved and not merged | A maintainer approved and nobody asked for changes. It says what still stops the merge. |
| Changes asked for on your own pull request | And you haven't pushed or answered since. |
| No first reply yet | No maintainer has said anything. A bot's comment isn't a reply. When another reviewer was asked, it shows after three days. |
| Someone else commented, and nobody answered | On an issue, such as an offer to help. |
| Stuck | You had the last word on a pull request at least 14 days ago. |

First-time contributors come first within a group, then the longest wait. Left out, and counted at the bottom: drafts, bots,
what another maintainer is handling, what waits on the contributor, and anything untouched for 90 days (`--days`).

It can be wrong where GitHub can't tell: "I'll look tomorrow" from you counts as your answer.

## Get it every morning

Set Scout up with GitHub as its only tool. This part needs Claude Code, signed in on a paid Claude plan.

- **On a Mac:** in [the app's setup](getting-started.md), leave only GitHub ticked and enter your repositories.
- **In a terminal, on a Mac or Linux:** run [the installer](../README.md#without-the-app-or-on-linux), leave only `github`
  ticked, and enter your repositories.

Each briefing then puts the list among your action items, and later runs that day keep it up to date. Name the
repositories: a scheduled run reads only those, and of those only the public ones you can merge in.

## What it reads, and what it can't do

- `scoutctl github waiting` only reads. Every call it makes is a `GET`, about one for each open pull request and commented
  issue. Nothing goes to Claude or to Scout's makers.
- It shows titles and account names. It never shows or saves what an issue, pull request or comment says.
- In a scheduled run, those titles go to Claude under your own account. The run is told to treat them as data and never to
  comment, review, label, close, merge or approve a workflow. That is an instruction to the model, not a lock.
