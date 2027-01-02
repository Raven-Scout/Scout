# Extending Scout

What it takes to add a connector, a skill or an instruction, and which files each one touches. Set up your clone
with [CONTRIBUTING.md](../CONTRIBUTING.md) first. Paths are relative to the repo root.

## Add a connector

**Start without code.** Any tool connected to Claude Code can become a *custom connector* in your own Scout: run
`/scout-connect` in Claude Code, or `scoutctl connectors setup` in a terminal. Scout drafts the definition, you
confirm it, and it survives upgrades. See [Custom connectors](../plugin/README.md#custom-connectors). For most tools
this is all you need.

A **built-in connector** is worth a pull request when many people use the tool and its instructions need care that a
draft doesn't give: what to skip, what a message does and doesn't prove, how to follow up. Please open an
[Ideas discussion](https://github.com/Raven-Scout/Scout/discussions/categories/ideas) first.

| File | What goes there |
|---|---|
| `plugin/phases/connectors/<key>.md` | The instructions a run follows. |
| `plugin/templates/connector-probes.yaml` | How setup finds the tool: one call that only reads, or a `bash` command. |
| `plugin/engine/scout/connectors.yaml` | Its row in connector health: name, tier, which runs need it, what to say when it fails. |
| `plugin/README.md` | A row in "Supported Connectors". |

**The instructions.** Copy the shape of [`fathom.md`](../plugin/phases/connectors/fathom.md): one file, one section
per job, each with its own header.

```markdown
---
phase: connector
name: <key>
slot: inbound-scan
mode: [consolidation, briefing]
requires: <key>
---
```

- `requires` must be the key you used in `connector-probes.yaml`. If they differ, the section is never used;
  `test_connector_key_invariant.py` catches it.
- `slot` is the job: `inbound-scan` (what is new), `outbound-scan` (what the owner did), `query` (what a briefing
  looks up).
- `mode` is the kinds of run that get the section. Leave one out if the tool doesn't help there: every line is read
  on every run.
- Only name tools that read. Treat what the tool returns as a lead to check, not as a fact.

**The health row.** Its key isn't the one above: it is how Scout's log names the tool. For an MCP tool called
`mcp__claude_ai_Granola__list_meetings` that is `mcp:claude_ai_Granola`. `required_in_types` lists the kinds of run
that count as failing without it, so for a new connector leave it as `[]`.

**The app's labels.** Add the key's label to `displayNames` in `apps/macos/Scout/Engine/ConnectorDetection.swift`, and
the health key's to `DisplayName.swift`. You can edit these without a Mac: CI builds the app and runs its tests.

**`tier` decides how much else changes.** With `tier: community` that is all of it. `tier: official` also puts the
connector in the Mac app's list, which adds these steps, in the same commit:

1. From `plugin/engine`, regenerate the snapshot:
   `.venv/bin/python -m scout.scripts.connectors_snapshot --no-also-write-app-fixture`
2. From the repo root, copy it to both app copies: `plugin/engine/scout/connectors.snapshot.json` over
   `apps/macos/Scout/Resources/connectors.snapshot.json` and
   `apps/macos/ScoutTests/Fixtures/connectors.snapshot.json`.
3. Update the tests that pin the list: `plugin/engine/tests/unit/test_scripts_connectors_snapshot.py`, and
   `ConnectorHealthServiceTests.swift` with `fallbackConnectors` in `ConnectorHealthService.swift`.

## Add a skill or a command

A skill is something Claude Code can do when the plugin is installed. It is one file,
`plugin/skills/<name>/SKILL.md`:

```markdown
---
name: scout-example
description: What it does, and when Claude should use it. Claude decides from this line alone.
---

The steps to follow.
```

A slash command is the same thing in `plugin/commands/<name>.md`, for something people start by name. Nothing else
has to list either of them.

- Read and change the vault through `scoutctl`, never with `cat`, `grep` or a direct edit. `scoutctl` applies the
  owner's privacy settings. [`scout-ask`](../plugin/skills/scout-ask/SKILL.md) shows how to find it from any folder.
- Say what to do when a command fails, not only when it works.
- Everything the skill reads must be under `plugin/`. Nothing outside it is installed.

Check it, then try it in a session that loads your copy of the plugin (this one uses your Claude account):

```bash
claude plugin validate plugin
claude --plugin-dir plugin
```

Add the skill to the README's list of commands if people will start it themselves.

## Change what a run does

A run's instructions are assembled from `plugin/phases/`: `core/` for every run, `connectors/` for the tools a person
has, `modes/` and `research/` for the nightly and research runs. Change the source file there, never an assembled
`SKILL.md`.

- Keep it short. Every line is read on every run, and paid for by the person running Scout.
- A new rule should come with a case that shows it working. The
  [eval harness](../plugin/engine/tests/eval/README.md) runs Scout on invented data and scores the result. Its model
  runs use your own Claude account, so if you can't run one, say so in the pull request and we will.
- `scripts/check.py` runs the tests that check these files.
