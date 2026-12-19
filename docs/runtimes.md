# Agent runtimes: the evidence table

Which agent CLIs run Scout's scheduled runs, and what was checked for each.
This file is the record that spec
[`2026-11-13-runtime-agnostic-design.md`](./superpowers/specs/2026-11-13-runtime-agnostic-design.md)
§13 asks for. Any claim about a runtime, in the README, on the site or in the
app, must point at its row here.

One row per runtime. A cell holds a result and a date, a version, or "not yet".

| Runtime | CLI version tested | Tier | Gate probe | Conformance suite | `kb-gate` | Privacy scenario | Needs | Shipped in |
|---|---|---|---|---|---|---|---|---|
| Claude Code (`claude-code`) | 2.1.318 | F | passed, 2026-11-16 | not yet built | not yet run through the new path | not yet | paid Claude plan | v0.18.15 |
| Antigravity CLI (`antigravity`) | 1.5.25 (fake model, not in CI) | D: `check` refuses `tier_too_low` until plan 2E's probe proves its hooks; L at best | fake-model hook probe passed, 2026-12-07, agy 1.5.25 (#899); skipped in CI | not yet (plan 2E) | not yet (no real-model run before the isolation OK, plan decision 11) | not yet | Google AI Pro login, signed into its run template once with `scoutctl agent-runtime signin antigravity` (#911) | not yet: adapter registered in v0.18.28, every run refused |
| Codex CLI (`codex`) | 0.172.0 (fake model, not in CI) | D: `check` refuses `tier_too_low` until a probe proves its hooks; L at best (no post-tool hook) | fake-model hook probe passed, 2026-11-28, codex 0.172.0 (findings §8.4); skipped in CI | not yet | not yet | not yet | `codex login` into the run template, an API key preferred (see below) | not yet: preview (#889), run home and `install` in place, every run refused |
| Gemini CLI (`gemini`) | 0.71.1 (fake model, not in CI) | D: `check` refuses `tier_too_low` until a probe proves its hooks; L at best (no post-tool hook) | fake-model hook probe passed, 2026-11-28, gemini 0.71.1 (findings §8.4); skipped in CI | not yet | not yet | not yet | paid Gemini API key, Vertex AI or Code Assist Standard/Enterprise, set in the run template (see below) | not yet: preview (#889), run home and `install` in place, every run refused |

### Default models

- **Antigravity CLI:** `gemini-4-neon-medium`, the owner's pick from `agy models`, which marks no default of
  its own. It is only a default: a slot's `model:`, or `agent_runtimes.antigravity.model` in
  `scout-config.yaml`, wins over it. Only `gemini-…` ids are accepted.
- **Codex CLI:** `gpt-6.2-sol`, priority 1 in `codex debug models` on 0.172.0 (`gpt-6.2-astra`, priority 2,
  is its most capable). Read signed out: still to be checked with a signed-in codex.
- **Gemini CLI:** `auto`, the CLI's own routing between its models. Read signed out: still to be checked with
  a signed-in gemini.
- For each, a slot's `model:` wins over the default.

### Where each row's evidence is

A row may only claim what `main` shows. As of 2026-12-19:

- **Antigravity CLI:** the adapter, its gate translation, the fake-model probe and `agent-runtime install`
  are merged (#898, #899, #900, #903, #904, #909), and so is `agent-runtime signin antigravity`, which signs
  the run template in from the owner's terminal (#911). The probe's live run is recorded in #899 and in plan
  2C's notes ([plan](./superpowers/plans/2026-11-24-runtime-agnostic-phase2-antigravity.md)). CI has no agy, so
  `test_hook_probe.py`'s live tests skip there and only the stand-in CLI tests run.
- **Codex CLI and Gemini CLI:** the adapters, gates and fake-model probe are merged; the probe's run on
  codex 0.172.0 and gemini 0.71.1 is findings §8.4
  ([findings](./superpowers/specs/2026-11-16-runtime-agnostic-phase0-findings.md)). Both are in
  `registry._FACTORIES` as preview (#889), so `agent-runtime list` shows them and a slot can name them, but
  `capabilities()` is still the declared set, so `check` refuses every run (`tier_too_low`). Like agy, each
  runs in its own HOME cloned from a template under `~/.scout-agent-homes/<runtime>/template`, which
  `scoutctl agent-runtime install codex|gemini` makes with Scout's hooks (`.codex/hooks.json`,
  `.gemini/settings.json`); it never writes the owner's own `~/.codex` or `~/.gemini`, and a run's sandbox
  can't read them. Neither needs a first start. A codex run also gets `CODEX_HOME` pointed at its own home.
  `install --check` reports the template's hooks and, for codex, whether a clone of it is signed in
  (`codex login status`); `check` refuses a run whose template reads signed out (`signed_out`). Gemini CLI
  has no sign-in status command, so its check reads only the template's chosen sign-in method.
  Still open: the macOS sandbox carve-outs for each CLI's own state folders (no `AGENT_DATA_DIRS` entry yet,
  so a sandboxed run fails closed where it writes them), and a probe-backed `capabilities()`.
- **Signing in a run template:** codex, with `CODEX_HOME=~/.scout-agent-homes/codex/template/.codex codex
  login`. An API key is the safer pick: every run gets a fresh clone and is thrown away, and whether a ChatGPT
  sign-in's refresh token survives that is untested. Gemini CLI, with a sign-in method in the template's
  `.gemini/settings.json` (`security.auth.selectedType`) and its key in that folder's `.env`. Then
  `scoutctl agent-runtime install <runtime> --check`. `agent-runtime signin` is agy's only: for codex and
  gemini it refuses and prints these steps.
- A row changes when the PR that makes it true merges, in that same PR, as below.

## The columns

- **CLI version tested:** the version the gate probe last passed on.
- **Tier:** spec §8.3. F and L may run on the vault. S exists on paper only.
  A runtime at Tier D may not read the vault.
- **Gate probe:** `scoutctl gates probe` (spec §3.5). It runs the CLI once,
  with the runners' flags, against a local fake model in a throwaway vault,
  and passes when Scout's `kb-read-gate` hook blocks the probe's read. It
  costs nothing and uses no credentials. The runners run it before each
  scheduled run and skip the run when it fails.
- **Conformance suite:** spec §11.2, built in Phase 2 with the first
  non-Claude adapter.
- **`kb-gate`:** `plugin/scripts/eval.sh kb-gate` (the KB-writing release
  gate), run on this runtime through `scoutctl agent-runtime exec`. Phase 1
  task 1.9 records Claude Code's date here.
- **Privacy scenario:** spec §11.3's eval scenario, run on this runtime.
- **Needs:** the subscription or account a scheduled run uses.
- **Shipped in:** the first Scout release whose runners launch through this
  runtime's adapter.

## How a row is updated

- **Gate probe and CLI version:** run `scoutctl gates probe --json` against
  a throwaway vault (`--vault <empty dir>`), never your real one. Copy
  `claude_version` and the date of `checked_at`.
- **`kb-gate` and privacy scenario:** these start a model session on the
  maintainer's own login. Run them only with the maintainer's OK, and record
  the date and pass or fail.
- A row changes in the same PR as the evidence it records.
