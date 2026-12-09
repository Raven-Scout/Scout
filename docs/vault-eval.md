# Running the vault eval

The vault eval asks whether an agent answers questions about the owner's work better with Scout's notes,
the raw sources they came from, or both, and whether the RelateDB graph adds anything. The plan (question
mix, thresholds, decisions) lives outside this repo with the owner. This page covers the commands.

Everything below runs on the owner's computer. **Items, gold answers, exports and results never go in any
repo.** The commands refuse a destination inside this repository or any checkout of it, and write
owner-only files (folders 0700, files 0600) under `~/.scout-worktrees/vault-eval-data/` by default.

All commands are `plugin/scripts/eval.sh <command>`; add `--help` to any of them.

## 1. Settings

```bash
plugin/scripts/eval.sh vault-eval-config --out ~/.scout-worktrees/vault-eval-data/settings.yaml
```

Every open decision is a setting with the plan's suggested default: what counts as a source, the window and
cut points, the Slack scope, the audit size, the per-session cap, the spend cap and the thresholds. Edit the
file before the freeze, never after. Pass `--config <file>` to every later command.

## 2. Raw export (sessions on your login)

```bash
plugin/scripts/eval.sh vault-eval-export --config <settings>
```

GitHub goes through `gh api`. Granola, Slack, Gmail and Linear are exported week by week through headless
sessions that may use only that one connector and a staging folder. The command prints the session count and
the most it can cost, then waits for Enter. `--import <folder>` files records you already have as
`<source>.jsonl` instead.

## 3. Corpora

```bash
plugin/scripts/eval.sh vault-eval-corpus --config <settings>
```

One `raw-sources/` folder per cut point, one file per conversation, holding only what was said by the cut,
with an `INDEX.jsonl` that maps Slack permalinks, Linear keys and GitHub links to files.

## 4. Items and the owner's audit

Draft the items (JSONL, one `EvalItem` per line; see `vault_eval/items.py`) into an owner-only file, then:

```bash
plugin/scripts/eval.sh vault-eval-check --config <settings> --items <items.jsonl> --vault <vault repo> \
  --sheet <audit.jsonl>
# mark each sheet row's label right, wrong or fix, then:
plugin/scripts/eval.sh vault-eval-apply-labels --items <items.jsonl> --sheet <audit.jsonl>
```

## 5. Pilot and judge calibration

```bash
plugin/scripts/eval.sh vault-eval-run --config <settings> --items <items.jsonl> --vault <vault repo> \
  --dry-run --held-out only
plugin/scripts/eval.sh vault-eval-answer-sheet --run <run folder> --items <items.jsonl> --out <answers.jsonl>
# mark each answer pass true or false
```

## 6. Freeze and the full run

Set `models` and `judge_model` to exact model IDs in the settings, then:

```bash
plugin/scripts/eval.sh vault-eval-freeze --config <settings> --items <items.jsonl> --out <manifest.json>
plugin/scripts/eval.sh vault-eval-run --config <settings> --items <items.jsonl> --vault <vault repo> \
  --manifest <manifest.json> --owner-labels <answers.jsonl> --repeats \
  --extra-pythonpath <relate-db site-packages>
```

The run prints its session count and ceiling and waits for Enter. It refuses to start when the ceiling
passes the spend cap unless you pass `--allow-over-cap`. A run without a manifest is a dry run: its
report previews the rules and decides nothing. A model judge that hasn't matched the owner's labels makes
the scores not count either.
