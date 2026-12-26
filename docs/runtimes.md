# Agent runtimes: the evidence table

Which agent CLIs run Scout's scheduled runs, and what was checked for each.
This file is the record that spec
[`2026-11-13-runtime-agnostic-design.md`](./superpowers/specs/2026-11-13-runtime-agnostic-design.md)
§13 asks for. Any claim about a runtime, in the README, on the site or in the
app, must point at its row here.

One row per runtime. A cell holds a result and a date, a version, or "not yet".

| Runtime | CLI version tested | Tier | Gate probe | Conformance suite | `kb-gate` | Privacy scenario | Needs | Shipped in |
|---|---|---|---|---|---|---|---|---|
| Claude Code (`claude-code`) | 2.1.318; 2.1.357 on Linux | F | passed, 2026-11-16; on Linux 2026-12-23, with the plugin loaded by `--plugin-dir` | not yet built | not yet run through the new path | not yet | paid Claude plan | v0.18.15 |
| Claude Code, local model (`claude-code-local`) | a stand-in `claude` and stand-in servers only; needs Claude Code 2.1.257 or newer | F once the gate probe passes, as for Claude Code; no spend cap | the same probe as Claude Code; not run with a local model | not yet built | not yet run through the new path | not yet | a model server on this machine and the owner's consent, which names the server and the model | not released |
| Antigravity CLI (`antigravity`) | 1.5.25 (fake model, not in CI) | D: `check` refuses `tier_too_low` until plan 2E's probe proves its hooks; L at best | fake-model hook probe passed, 2026-12-07, agy 1.5.25 (#899); skipped in CI | not yet (plan 2E) | not yet (no real-model run before the isolation OK, plan decision 11) | not yet | Google AI Pro login, signed into its run template once with `scoutctl agent-runtime signin antigravity` (#911) | not yet: adapter registered in v0.18.28, every run refused |
| Codex CLI (`codex`) | 0.172.0 (fake model, not in CI) | D: `check` refuses `tier_too_low` until a probe proves its hooks; L until a post-tool hook is shown to add a label (see below) | fake-model hook probe passed, 2026-11-28, codex 0.172.0 (findings §8.4); skipped in CI | not yet | not yet | not yet | `codex login` into the run template with a ChatGPT account (an API key works too; see below) | not yet: preview (#889), run home and `install` in place, every run refused |
| Gemini CLI (`gemini`) | 0.71.1 (fake model, not in CI) | D: `check` refuses `tier_too_low` until a probe proves its hooks; L until a post-tool hook is shown to add a label (see below) | fake-model hook probe passed, 2026-11-28, gemini 0.71.1 (findings §8.4); skipped in CI | not yet | not yet | not yet | paid Gemini API key, Vertex AI or Code Assist Standard/Enterprise, set in the run template (see below) | not yet: preview (#889), run home and `install` in place, every run refused |

### Default models

- **Antigravity CLI:** `gemini-4-neon-medium`, the owner's pick from `agy models`, which marks no default of
  its own. It is only a default: a slot's `model:`, or `agent_runtimes.antigravity.model` in
  `scout-config.yaml`, wins over it. Only `gemini-…` ids are accepted.
- **Codex CLI:** `gpt-6.2-sol`, priority 1 in `codex debug models` on 0.172.0 (`gpt-6.2-astra`, priority 2,
  is its most capable). Read signed out: still to be checked with a signed-in codex.
- **Gemini CLI:** `auto`, the CLI's own routing between its models. Read signed out: still to be checked with
  a signed-in gemini.
- For each, a slot's `model:` wins over the default.
- **Claude Code (local model):** none. The model is the one the owner's consent names, and a slot's `model:` that
  names another refuses the run (`local_target_changed`).

### Where each row's evidence is

A row may only claim what `main` shows. The tests behind each claim are in
[What the tests show on Linux](#what-the-tests-show-on-linux). As of 2026-12-23:

- **Claude Code (local model):** the adapter is merged (#1032). It starts the same `claude` with the same hooks and
  permission flags, and the same gate probe has to pass. No real local model has been tried
  ([design](./superpowers/specs/2026-12-12-local-model-runtime-design.md)).
- **Antigravity CLI:** the adapter, its gate translation, the fake-model probe and `agent-runtime install`
  are merged (#898, #899, #900, #903, #904, #909), and so is `agent-runtime signin antigravity`, which signs
  the run template in from the owner's terminal (#911). The probe's live run is recorded in #899 and in plan
  2C's notes ([plan](./superpowers/plans/2026-11-24-runtime-agnostic-phase2-antigravity.md)). CI has no agy, so
  `test_hook_probe.py`'s live tests skip there and only the stand-in CLI tests run.
  - A run needs agy 1.6.2 or later (`antigravity.MIN_VERSION`); `check` refuses an older one
    (`version_unverified`). Per agy's changelog, before 1.5.27 a hook's `deny` was silently allowed on some tools,
    and before 1.6.2 changing a setting could drop saved `deny` rules.
  - agy ignores a user hook that fails (since 1.5.25, by design), so a run's settings also turn off Auto mode and
    set `toolPermission: strict`. Taken from agy's docs, not yet measured. Plan 2E's probe has to show, on 1.6.2
    or later, that with Scout's hook broken no read, write, edit or command goes through, and that with it working
    `auto_approve` still lets allowed calls run, reads included: agy's docs say strict asks before those too.
- **Codex CLI and Gemini CLI:** the adapters, gates and fake-model probe are merged; the probe's run on
  codex 0.172.0 and gemini 0.71.1 is findings §8.4
  ([findings](./superpowers/specs/2026-11-16-runtime-agnostic-phase0-findings.md)). Both are in
  `registry._FACTORIES` as preview (#889), so `agent-runtime list` shows them and a slot can name them, but
  `capabilities()` is still the declared set, so `check` refuses every run (`tier_too_low`). Like agy, each
  runs in its own HOME cloned from a template under `~/.scout-agent-homes/<runtime>/template`, which
  `scoutctl agent-runtime install codex|gemini` makes with Scout's hooks (`.codex/hooks.json`,
  `.gemini/settings.json`); it never writes the owner's own `~/.codex` or `~/.gemini`. Neither needs a first
  start. A codex run also gets `CODEX_HOME` pointed at its own home. For gemini, `install` also writes the
  settings the hook probe runs with (hooks on, telemetry and usage statistics off, auto-update and its notice
  off).
  `install --check` reports the template's hooks and managed settings and, for codex, whether a clone of it is
  signed in (`codex login status`); `check` refuses a run whose template reads signed out (`signed_out`) or
  whose hooks or managed settings aren't what `install` writes. Gemini CLI has no sign-in status command, so
  its check reads only the template's chosen sign-in method.
- **What a codex or gemini run can read (#889 review):** each CLI's sign-in files (codex `.codex/auth.json`;
  gemini `.gemini/.env`, `oauth_creds.json` and `google_accounts.json`) are among Scout's secrets to every run's
  tools, in every copy, the run's own clone included. No run, Claude Code's included, reads any runtime's run
  template, in the kernel or the hooks, nor any agent CLI's folder in any home (#1159) except agy's own run
  home's `.gemini` and the shared skills folder, `~/.agents/skills`, so for now a codex or gemini run can't read
  its own clone's `.codex` or `.gemini` either and fails closed (see below). A codex, gemini or agy run also
  reads nothing of Claude Code's (`~/.claude`, `~/.claude.json`), except the Scout plugin its hooks start the
  engine from. A sign-in file that is a link or has a second name is refused by `install`, `install --check` and
  each new clone, before `codex login status` runs; one others can read is reported, refused by each clone, and
  made yours-only by `install`.
- **When `check` refuses a codex or gemini run (#889 review):** besides `tier_too_low` and `signed_out`, a run
  before the owner has consented to its provider (`provider_not_consented`), every run on the vault until the
  read gate can keep local-only paths from it (`local_only_unenforced`), a scheduled run outside the enforced
  run sandbox (`sandbox_not_enforced`; the runners and `agent-runtime exec` refuse it too), and a run while the
  vault holds a file the CLI would load as its own hooks or settings (`.codex/config.toml`, `.codex/hooks.json`,
  `.gemini/settings.json`: `vault_agent_config`).
- **Before codex or gemini runs are switched on** (each stays refused until all of these are done):
  - A probe-backed `capabilities()`. `PRE_TOOL_FAIL_CLOSED` and `TOOL_COVERAGE` are granted only once the
    hook probe measures them: for each tool kind (shell, file read, write and edit including codex's
    `apply_patch`, web, MCP, `view_image`), a row per hook failure (exit 1, exit 2, garbage output, empty
    output, slower than the CLI's hook timeout, killed), and positive controls (an allowing hook's effect
    shows). The result is cached in owner state under the account's home, never the vault, keyed by the CLI
    binary's real path and hash and the hooks code's hash, like Claude Code's gate probe record (#1154). Don't
    assume either CLI fails closed: Antigravity CLI 1.5.30's file tools go ahead when a hook fails (so said
    #889, with no record or test on `main`: the live tests cover agy's shell call only). Until then
    `capabilities()` is the declared set, and `check` refuses every run (`tier_too_low`).
  - Sandbox carve-outs for each run home's own CLI folder: a `hook_paths.RUN_HOME_AGENT_DIRS` entry, so the
    CLI reads its clone's `.codex` or `.gemini` as agy reads its `.gemini`, and an `AGENT_DATA_DIRS` entry for
    its writable data (such as codex's `sessions/` and `tmp/`). The sign-in files (`auth.json`, `.env`) stay
    denied to the run's tools by path in the hook layer (`hook_paths.agent_token_files`), and writes to them stay
    denied in the kernel (`AGENT_CONFIG_REDENY`, which re-denies writes only). Until then a sandboxed run fails
    closed where it reads or writes them.
  - With that entry, the clone's own `auth.json` and `.env` become readable in the kernel. Add a kernel read
    deny for them, and hook tests that the run's tools can't read them through `python -c`, `find -exec`,
    `cp`/`tar` and codex's `apply_patch`.
  - Check whether Gemini CLI loads workspace extensions from the vault's `.gemini/extensions/` (an extension
    can add MCP servers or hooks). If it does, add that folder to `check.VAULT_CONFIG`, so a run is refused
    while the vault holds one.
  - The read gate withholds local-only paths from a run that isn't Anthropic's. Until then `check` refuses every such
    run on the vault (`local_only_unenforced`), agy's included.
  - Tier L or F: the spec's §3.1 and §3.2 list a post-tool hook for both CLIs, from their docs. Nobody has run one
    for Scout, so whether it can add a note's label after a read, as Tier F needs, isn't known.
- **Git and gh config:** codex and gemini runs get the owner's git and gh config by default, like agy's
  (the owner's decision, 2026-12-19).
- **Signing in a run template:** codex, with your ChatGPT account:
  `CODEX_HOME=~/.scout-agent-homes/codex/template/.codex codex login`. An API key works too
  (`codex login --with-api-key`), but Scout doesn't need one. Every run gets a fresh clone and is thrown away,
  and whether a ChatGPT sign-in's refresh token survives that is still to be checked. Gemini CLI, with a sign-in
  method in the template's `.gemini/settings.json` (`security.auth.selectedType`) and its key in that folder's
  `.env`. Then `scoutctl agent-runtime install <runtime>` (it tidies what the sign-in left in the template),
  then `scoutctl agent-runtime install <runtime> --check`. `agent-runtime signin` is agy's only: for codex and
  gemini it refuses and prints these steps.
- A row changes when the PR that makes it true merges, in that same PR, as below.

## What the tests show on Linux

Every claim here has a test that runs on Linux; `tests/unit/test_runtimes_evidence.py` fails when one is renamed,
removed or made macOS-only. Paths are under `plugin/engine/tests/`. "In CI" says whether plugin-test's Ubuntu jobs run
it: they have none of the CLIs, so a test that starts a real one skips there and counts only as of the run named.

**Claude Code.** The live tests passed on Linux with 2.1.357 on 2026-12-23, against the fake model.

| Claim | Test | In CI |
|---|---|---|
| A run's shell read of a KB note is blocked. Without the plugin, or with `--bare`, it isn't, and the probe fails | `unit/test_runtimes_evidence.py::test_live_claude_probe_passes_with_scouts_hooks_and_fails_without_them` | no, needs claude |
| The hooks see the run's environment: the owner's own session isn't blocked | `unit/test_runtimes_evidence.py::test_live_claude_hooks_tell_a_run_from_the_owners_session` | no, needs claude |
| A run can't write the settings that decide its hooks | `unit/test_runtimes_evidence.py::test_live_claude_run_cant_write_its_own_hook_settings` | no, needs claude |
| After a Read of a note, its privacy label reaches the model (what Tier F has over Tier L) | `unit/test_runtimes_evidence.py::test_live_claude_labels_a_note_after_a_read` | no, needs claude |
| The call is blocked when Scout's launcher exits 1, is killed or is missing | `unit/test_runtimes_evidence.py::test_live_claude_blocks_a_runs_read_when_scouts_engine_cant_start` | no, needs claude |
| A failed probe, or one for another version, takes the hook capabilities away | `unit/test_agent_runtime_claude_code.py::test_capabilities_drop_hooks_when_probe_failed`, `unit/test_agent_runtime_claude_code.py::test_capabilities_drop_hooks_when_probe_is_for_another_version` | yes |
| The probe uses the runners' permission flags and carries no real credential | `unit/test_gate_probe.py::test_probe_flags_match_the_runners_launch`, `unit/test_gate_probe.py::test_probe_env_has_no_real_credentials` | yes |

**Claude Code (local model).** Tested with a stand-in `claude` and stand-in servers.

| Claim | Test | In CI |
|---|---|---|
| Its tier is Claude Code's, from the same gate probe, without the spend cap; unproven hooks refuse its runs | `unit/test_agent_runtime_claude_code_local.py::test_it_cant_cap_its_own_spend_so_the_run_limits_apply`, `unit/test_agent_runtime_claude_code_local.py::test_unproven_hooks_still_refuse` | yes |
| A run needs the owner's consent, and one pointed at another server or model is skipped | `unit/test_agent_runtime_claude_code_local.py::test_a_run_needs_the_owners_consent_first`, `unit/test_agent_runtime_claude_code_local.py::test_a_run_pointed_elsewhere_is_skipped_not_switched` | yes |
| A run and its subagents aren't offered WebSearch, whose results a local server would make up; a Claude run's launch is unchanged | `unit/test_agent_runtime_claude_code_local.py::test_only_a_local_run_goes_without_web_search` | yes |
| A scheduled run outside the run sandbox is refused | `unit/test_agent_runtime_claude_code_local.py::test_a_scheduled_run_outside_the_sandbox_is_refused` | yes |

**The other vendors' CLIs.**

| Claim | Test | In CI |
|---|---|---|
| The runners' gate probe refuses each one, and starts its CLI only for `--version` | `unit/test_runtimes_evidence.py::test_the_runners_gate_probe_refuses_a_preview_runtime_and_starts_no_session` | yes |
| `check` refuses each one's runs (`tier_too_low`) | `unit/test_agent_runtime_antigravity.py::test_antigravity_is_refused_until_proven`, `unit/test_agent_runtime_codex.py::test_registered_is_not_allowed_every_run_is_refused_until_a_probe_proves_its_hooks`, `unit/test_agent_runtime_gemini.py::test_registered_is_not_allowed_every_run_is_refused_until_a_probe_proves_its_hooks` | yes |
| Past the tier, consent, the run sandbox and local-only paths each still refuse a scheduled run | `unit/test_agent_runtime_antigravity.py::test_antigravity_is_refused_until_proven`, `unit/test_agent_runtime_codex_gemini_hardening.py::test_the_runs_own_home_is_what_rule_4b_compares`, `unit/test_agent_runtime_codex_gemini_hardening.py::test_a_scheduled_run_outside_the_sandbox_is_refused` | yes |
| Linux has no run sandbox yet, so no scheduled run of one can start there | `unit/test_sandbox_backend.py::test_a_scheduled_run_keeps_its_documented_unavailable_mode`, `unit/test_agent_runtime_cli.py::test_exec_never_starts_another_vendors_cli_outside_the_sandbox` | yes |
| The hook probe passes on a stand-in CLI that obeys the generated hook, and fails on one that skips it | `unit/test_hook_probe.py::test_probe_passes_when_the_cli_runs_the_generated_hook`, `unit/test_hook_probe.py::test_probe_fails_when_the_cli_skips_the_hook` | yes |
| The real CLI obeys the generated hook, and the probe fails without it. Last passed on the versions in the first table; not rerun for this section | `unit/test_hook_probe.py::test_live_probe_passes_with_the_gate_and_fails_without_it` | no, needs the CLI |
| In a run, a tool the translation doesn't know is denied; a check that is slow or crashes denies | `unit/test_pre_tool_hook.py::test_a_tool_outside_the_allowlist_is_denied_in_a_run_only`, `unit/test_pre_tool_hook.py::test_the_watchdog_denies_a_slow_check_before_the_clis_timeout`, `unit/test_pre_tool_hook.py::test_main_denies_when_a_gate_raises`, `unit/test_pre_tool_hook.py::test_main_denies_agy_when_a_gate_raises` | yes |
| The hook command prints the CLI's own deny when Scout can't start | `unit/test_agent_runtime_gate_translate.py::test_the_fallback_command_prints_the_deny_when_scouts_entry_fails`, `unit/test_agy_gate_translation.py::test_the_fallback_command_prints_agys_deny_when_scouts_entry_fails` | yes |
| A run never starts in the owner's home, and none of the runner's keys reach it | `unit/test_agent_runtime_antigravity.py::test_agy_never_launches_without_its_own_home`, `unit/test_agent_runtime_antigravity.py::test_the_runners_keys_never_reach_agy`, `unit/test_agent_runtime_codex.py::test_a_run_never_starts_with_the_owners_home`, `unit/test_agent_runtime_codex.py::test_the_runners_keys_never_reach_codex`, `unit/test_agent_runtime_gemini.py::test_a_run_never_starts_with_the_owners_home`, `unit/test_agent_runtime_gemini.py::test_the_runners_keys_never_reach_gemini` | yes |
| The rules keep every other agent CLI's folder, and Claude Code's, from its runs; `~/.agents/skills` stays readable | `unit/test_agent_runtime_codex_gemini_hardening.py::test_a_per_run_home_run_reads_no_agent_cli_folder_nor_claudes`, `unit/test_run_agent_cli_reads.py::test_both_layers_read_the_shared_skills_folder_and_nothing_else_in_agents` | yes |
| Its runs get the owner's git and gh config, and nothing of ssh, npm or uv | `unit/test_agent_runtime_install.py::test_account_config_env_points_git_and_gh_at_the_owners_config` | yes |
| A slot's `model:` wins over `agent_runtimes.<id>.model`, which wins over the default | `unit/test_agent_runtime_resolve.py::test_other_runtime_model_precedence` | yes |

**Antigravity CLI.**

| Claim | Test | In CI |
|---|---|---|
| agy never runs a run's shell call that its hook didn't approve: a failed, killed, empty or garbled hook included. Last run on 1.5.25 (#899); not rerun for this section | `unit/test_hook_probe.py::test_live_agy_never_runs_a_runs_call_its_hook_didnt_auto_approve` | no, needs agy |
| `check` refuses a run whose template reads signed out | `unit/test_agent_runtime_auth_cache.py::test_the_check_refuses_a_run_the_record_says_is_signed_out` | yes |
| Scout's answer to agy is never empty | `unit/test_agy_gate_translation.py::test_reply_is_never_empty` | yes |
| `install` writes Scout's hooks in the template and never touches the owner's `~/.gemini` | `unit/test_agent_runtime_install.py::test_install_runs_the_first_start_prunes_and_writes_the_hooks`, `unit/test_agent_runtime_install.py::test_install_never_touches_the_owners_own_gemini` | yes |
| `signin` starts agy in the template, and needs a terminal | `unit/test_agent_runtime_signin.py::test_signin_starts_agy_in_the_template_with_a_runs_environment`, `unit/test_agent_runtime_signin.py::test_signin_needs_a_terminal` | yes |

**Codex CLI and Gemini CLI.**

| Claim | Test | In CI |
|---|---|---|
| `install` writes Scout's hooks in a private template, without the CLI, and never touches the owner's own folder | `unit/test_agent_runtime_install_codex_gemini.py::test_install_writes_scouts_hooks_into_a_private_template_without_the_cli`, `unit/test_agent_runtime_install_codex_gemini.py::test_install_never_touches_the_owners_own_cli_home` | yes |
| `check` refuses a run whose hooks or managed settings aren't what `install` writes | `unit/test_agent_runtime_codex_gemini_hardening.py::test_the_runs_own_home_is_what_rule_4b_compares`, `unit/test_agent_runtime_codex_gemini_hardening.py::test_a_changed_managed_setting_is_drift_and_install_puts_it_back` | yes |
| `check` refuses a run while the vault holds a file the CLI would load as its own config | `unit/test_agent_runtime_codex_gemini_hardening.py::test_a_vault_config_the_cli_would_load_refuses_its_runs` | yes |
| `check` refuses a run whose template reads signed out | `unit/test_runtimes_evidence.py::test_check_refuses_a_codex_or_gemini_run_whose_template_is_signed_out` | yes |
| A run's tools can't read a sign-in file in any copy, and no run reads a template | `unit/test_agent_runtime_codex_gemini_hardening.py::test_a_codex_or_gemini_run_reads_no_template_and_its_tools_not_its_own_sign_in`, `unit/test_agent_runtime_codex_gemini_hardening.py::test_a_claude_run_cant_read_any_template` | yes |
| A sign-in file that is a link or has a second name is refused; one others can read is made yours-only | `unit/test_agent_runtime_codex_gemini_hardening.py::test_a_linked_sign_in_is_refused_everywhere`, `unit/test_agent_runtime_codex_gemini_hardening.py::test_a_hard_linked_or_open_sign_in_is_refused_and_install_tightens_its_mode` | yes |
| Codex's sign-in is read from `codex login status` in a throwaway clone, Gemini CLI's from the template's files | `unit/test_agent_runtime_codex.py::test_auth_status_asks_a_throwaway_clone_of_the_template`, `unit/test_agent_runtime_gemini.py::test_auth_is_told_from_the_templates_files_without_starting_gemini` | yes |
| `signin` refuses both and prints their own steps | `unit/test_agent_runtime_install_codex_gemini.py::test_signin_is_agys_and_says_how_codex_and_gemini_sign_in` | yes |

## What Linux can't show, or hasn't yet

**Needs a Mac.** Scout's run sandbox is macOS only, so on Linux the tests judge its list of rules, never the kernel.

- That the kernel enforces those rules on a run (`integration/test_run_sandbox_kernel.py`, macOS only).
- Which of its own files each CLI must read and write inside that sandbox, and so the `RUN_HOME_AGENT_DIRS` and
  `AGENT_DATA_DIRS` entries for codex and gemini.
- The gate probe's own network limit. On Linux it relies on environment settings alone, and refuses when they can't
  keep it on the machine.
- agy's Keychain sign-in, and that a run's agy can't open a browser.
- The instant copy of a template (an APFS clone). Linux makes a plain copy.

**Needs a signed-in account.**

- `kb-gate` and the privacy scenario, for every runtime: both start a real model session.
- The default models of codex and gemini, read signed out so far.
- Whether a ChatGPT sign-in still works after its refresh token was used in a clone that was thrown away.
- What each CLI prints at a real usage limit.
- Which tools a real model is offered, which the conformance suite has to cover.

**Needs only the CLI installed**, on Linux too: no account and no Mac.

- A fresh live probe of the current codex, gemini and agy.
- The hook-failure table for each kind of tool, which `PRE_TOOL_FAIL_CLOSED` and `TOOL_COVERAGE` wait for.
- Whether codex's and gemini's post-tool hooks can add a label.
- Whether Gemini CLI loads extensions from the vault.

## The columns

- **CLI version tested:** the version the gate probe last passed on.
- **Tier:** spec §8.3. F and L may run on the vault. S exists on paper only.
  A runtime at Tier D may not read the vault.
- **Gate probe:** one run of the CLI, with the runners' flags, against a
  local fake model in a throwaway vault. It passes when Scout's hook blocks
  the probe's read of a note. It costs nothing and uses no credentials.
  - Claude Code: `scoutctl gates probe` (spec §3.5). The runners run it
    before each scheduled run and skip the run when it fails.
  - The others: `python -m scout.agent_runtimes.hook_probe <id>`, by hand
    only. For them the runners' `scoutctl gates probe --runtime <id>` starts
    no session. It fails until the adapter's `capabilities()` has the hooks
    proven, which none has yet.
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

- **Gate probe and CLI version:** for Claude Code, run `scoutctl gates probe
  --json` against a throwaway vault (`--vault <empty dir>`), never your real
  one. Copy `claude_version` and the date of `checked_at`. For the others,
  run `python -m scout.agent_runtimes.hook_probe <id> --json`, and copy
  `version` and the day you ran it.
- **A claim about how a run behaves:** add it to the table for its runtime with
  the test that shows it. The live tests run where the CLI is installed:
  `pytest tests/unit/test_runtimes_evidence.py tests/unit/test_hook_probe.py`
  from `plugin/engine`.
- **`kb-gate` and privacy scenario:** these start a model session on the
  maintainer's own login. Run them only with the maintainer's OK, and record
  the date and pass or fail.
- A row changes in the same PR as the evidence it records.
