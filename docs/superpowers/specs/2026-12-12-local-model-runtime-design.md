# Local-model runtime: Claude Code on a model server on this machine

**Status:** draft for the owner's review · **Date:** 2026-12-12
**Builds on:** [runtime-agnostic design](2026-11-13-runtime-agnostic-design.md) (§8: agent runtimes, tiers, consent, run limits) and the [eval harness](2026-10-12-eval-harness-design.md)

## Intent

Some scheduled runs could use an open-weights model that runs on the owner's own Mac. The
vault's text is then not sent to a model provider, and the run costs nothing per token.

Only the model's traffic stays on the machine. WebFetch, MCP servers and the run's Slack or
Telegram messages work as in any other run, so what a run fetches, asks a server or sends
still leaves it. WebSearch is off (see "What a local run doesn't have").

This adds a second agent runtime, `claude-code-local`, so a slot can be pointed at a local
model, and it extends the eval harness so a local model can be measured on the
synthetic vault before any live slot uses it.

The harness stays Claude Code. Its hooks are where Scout's privacy gates live, and a model
server that speaks Anthropic's Messages API (llama.cpp's `llama-server` does) is enough for
Claude Code to drive it through `ANTHROPIC_BASE_URL`. No new agent CLI has to be probed.

## What ships

1. **`claude-code-local`**, a registered runtime (`scout/agent_runtimes/claude_code_local.py`).
   It subclasses the `claude-code` adapter: same binary, same permission flags, same gate
   probe. Five things differ:
   - The session's environment names a loopback endpoint, a dummy key and one model
     (`scout/agent_runtimes/local_endpoint.py`), and `--settings` says the same again.
   - A settings file that names another endpoint, provider or model refuses the run
     (`scout/agent_runtimes/local_settings.py`).
   - There is no `--max-budget-usd`. Claude Code prices a model it doesn't know with made-up
     numbers, so the adapter drops the `budget_cap` and `cost_estimate` capabilities. The
     run timeout and the daily token ceiling (§8.6) apply by default instead.
   - The model name is free-form (the name the server serves it under). A Claude alias or
     ID is refused, so a slot meant for `claude-code` can't run here by accident.
   - `--disallowedTools WebSearch` takes web search away from the session and its subagents.
2. **Eval harness:** `eval.sh run` takes `--endpoint`, `--model` and `--timeout`;
   `compare-models` takes `--b-endpoint`. A local session must report that it runs on the
   dummy key, or it is stopped.

## Settings

The owner names the server and the model when they consent, and both go into the owner-only
consent record (`~/.local/state/scout/provider-consent.json`), which a run can't write:

```bash
scoutctl privacy consent-provider local --endpoint http://127.0.0.1:9931 --model inkling-2-mini
```

Nothing is taken from `scout-config.yaml` for this, since a run can write that file. The
command to change the server or the model is the same one, and it is a new consent.

```yaml
agent_runtimes:
  claude-code-local:
    context_tokens: 65536             # optional; else the server's /props answer
    endpoint: http://127.0.0.1:9931   # optional; must be the recorded one
    model: inkling-2-mini             # optional; must be the recorded one
```

`localhost` is stored as `127.0.0.1`, and port 0 is refused.

A slot opts in with `agent_runtime: claude-code-local` in `.scout-state/schedule.yaml`.
Nothing changes for a vault that doesn't.

A **one-off run** (`scoutctl schedule run-once`, `/scout-research`) belongs to no slot, so no
slot's `agent_runtime:` reaches it: it uses `agent_runtimes.default`, which is `claude-code`
unless the owner sets it. The command prints the runtime before it starts the run.

**An unknown id in `schedule.yaml` stops more than its slot.** The scheduler refuses the whole
file when any slot's `agent_runtime:` isn't an id it knows. No scheduled run starts then, for
any slot, and no skip is recorded, because no runner ran. `scoutctl schedule validate` names the
slot. That rule was there before this runtime, and it is unchanged.

`context_tokens` becomes `CLAUDE_CODE_MAX_CONTEXT_TOKENS`. Without it Claude Code assumes a
much larger window than a local server has, and overruns it.

## Privacy rules: the two changes that need the owner's decision

Both rules are keyed on the registered id (`registry.LOCAL_RUNTIMES`), never on what an
adapter says about itself. That is the same rule `ANTHROPIC_RUNTIMES` already follows.

### 1. The session's environment (`exec.launch_env`)

A non-Anthropic runtime gets a short allowlist of the runner's environment, because its CLI
is another vendor's. A local runtime's CLI is Claude Code, but it gets an allowlist too
(`exec.LOCAL_ENV_ALLOW`): the same names, plus `CLAUDE_CONFIG_DIR`, `GIT_OPTIONAL_LOCKS` and
`SSH_AUTH_SOCK`. A variable not on the list, known today or added to Claude Code later, never
reaches the session. A run that needs another one (a token for a tool, say) doesn't have it.

The adapter then adds what the session needs (`local_endpoint.session_env`):

- the loopback endpoint and the dummy key, and empty proxy variables;
- the consented model, under every variable that names a model: the main one, the small and
  fast one, each family's default, and the ones for auto mode, web search and subagents.
  `CLAUDE_CODE_SUBAGENT_MODEL_FORCE=1` makes that the model of every subagent, whatever its
  definition says. Claude Code reads it from 2.1.257, so an older one is refused
  (`version_unverified`);
- `CLAUDE_CODE_PROVIDER_MANAGED_BY_HOST=1`, with which Claude Code ignores the provider,
  endpoint and credential variables of its settings files;
- every provider switch set to `0`: the known ones, plus any `CLAUDE_CODE_USE_*` that the
  claude binary or a settings file names;
- the gate probe's "no side traffic" settings.

`exec` then checks the finished environment itself (`local_endpoint.check_session_env`):
the endpoint must be plain http on loopback, the key must be the dummy, every model variable
must be the run's model, and no Claude token may be present. If not, nothing starts (exit 3).
As for `claude-code`, only the `claude` CLI may be started this way, never another binary
passed as `--bin`.

**Settings files.** In Claude Code a settings file's `env` replaces the variable the session
inherited ([environment variables](https://code.claude.com/docs/en/env-vars)), and other keys
name models and providers ([settings](https://code.claude.com/docs/en/settings)). So:

- the launch passes the same variables, `model` and `fallbackModel` through `--settings`, which
  comes before every settings file but a managed one. It also passes `availableModels` with only
  the run's model, and `enforceAvailableModels`. By the
  [docs](https://code.claude.com/docs/en/model-config#restrict-model-selection), a skill, a
  command or a `/model` that names another model is then ignored and the session's model is used.
  An entry there also allows a longer name that starts with it and a dash, and only managed
  settings can ask for an exact match. This is read from the docs, not tried with a real `claude`;
- a run is refused (`local_settings_conflict`) when any settings file that Claude Code reads
  for this vault names another endpoint, provider or model: the user's, the vault's, the git
  repo's, an installed plugin's or a managed one. The reason names the file and the key, never
  the value. A managed file may not set any of the session's own variables to something else,
  and a file that can't be read refuses too. For a plugin, that is its `settings.json`, its
  `hooks/hooks.json`, its `plugin.json` and the hook files that names. A hook's `model` in a
  skill's or an agent's frontmatter, or in a marketplace entry's inline hooks, isn't checked.

Two things in those files don't refuse. The top-level `model` key outside a managed file is where
Claude Code's `/model` saves the owner's default, and the run's own `--model` and `--settings`
come before it. And a few `ANTHROPIC_*` variables only set how much is logged or how a model is
described (`_HARMLESS_ANTHROPIC`); any other `ANTHROPIC_*` variable refuses, one Scout doesn't
know included.

**The Claude sign-in.** The retry wrapper looks up no stored Claude token for a local run and
drops one it inherited, so nothing the run starts has it. A Lab experiment's metered call
(`scoutctl lab experiment call`) is a `claude -p` of its own, which goes to Anthropic and is
billed. An experiment started by a local run, attached or detached, gets a refusal for each
such call (exit 3) and can do everything else.

A 401, a 403, a limit or a dropped connection that a local run meets comes from its own server.
`scout/run_failure.py` records it as `unknown`, never as an expired Claude login, a Claude usage
limit or a network problem, so it raises no sign-in alert, starts no login refresh and holds back
no other run. A dropped connection is still retried once, on the same server. Scout's own stops
(the time limit, the budget, a session that never started) keep their names.

### 2. The refusal rule (`check.evaluate`)

- **Consent is still required.** The provider id is `local`, so a run is refused
  (`provider_not_consented`) until the owner runs `scoutctl privacy consent-provider local`
  with a server and a model. The record lives outside the vault, where a run can't write it,
  so a run can't switch a later run to a local model on its own.
- **New code `local_target_changed`.** The run uses the recorded server and model or doesn't
  start. When `scout-config.yaml`, the slot's `model:` or `SCOUT_MODEL` names another one, the
  run is skipped, and run health says so. It is never switched to either. This record is the
  real protection; the checks on names and on the server's answers below catch mistakes.
- **`local_only_unenforced` doesn't apply.** That rule exists because local-only paths
  can't yet be kept from another provider. A model on this machine is not another
  provider, so there is nothing to keep back.
- **New code `local_settings_conflict`.** See "Settings files" above.
- **New code `endpoint_unavailable`.** A scheduled run is skipped when the settings are
  wrong or the server doesn't answer `GET /v1/models`. A stopped server is one skipped run,
  not a row of failed retries. The same holds when it stops between the runner's check and the
  start: `exec` checks again, and a refusal there before any session started is recorded as a
  skip with its reason, not as a failure. A server that stops while a session is going is a
  failed run.
- **New code `model_not_local`.** An address on this machine doesn't prove a model on this
  machine: a server here can pass requests on to a hosted model. So the server has to say
  that it runs the model itself, in the way its own documentation gives, and "can't tell" is
  a refusal:
  - Ollama's [`GET /api/tags`](https://docs.ollama.com/api/tags) gives a model that runs
    elsewhere a `remote_model` and a `remote_host`. A model that runs here has neither, and
    has the `digest` and `size` of its file.
  - `llama-server`'s
    [`GET /props`](https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md)
    gives `model_path`, the file it loaded. In router mode the model must already be loaded.
  - A name that ends in `:cloud` or `-cloud`
    ([Ollama's cloud models](https://docs.ollama.com/cloud/models)) is refused before the
    server is asked. That is a list of today's spellings, not the protection.

  Any other server (a proxy, a gateway) is refused, even one that does run a local model.
  Scout takes the server's word for where the model runs; it can't check. Setting
  `OLLAMA_NO_CLOUD=1` for Ollama itself is a second layer the owner can add.

Scout's own requests to the server (these, the ping and the context window) follow no redirect
and no proxy.

The refusal's code goes into the run's ledger row (`runtime_refusal`), so run health says why
the run was skipped.

The other rules are unchanged and apply as they do to any runtime that isn't Anthropic's:

- The gate probe must have passed for this `claude`, or the run is refused (`tier_too_low`).
- Only a run kind that reads no claude.ai connectors may use it (`mode_needs_connectors`).
  Today that is research runs.
- `agent-runtime exec` starts it only inside Scout's write sandbox, and asks `check` again.

### 3. A slot that may be set to a local model is skipped, not moved to Claude Code

When a runner can't resolve a slot's runtime, it runs the slot on `claude-code` and run health
says so. That stays the rule for every other runtime. For a slot set to a local model it would
be a silent switch to a billed service, so that run is skipped (`skipped_runtime`,
`local_unresolved`).

Two places decide it. When `scout-config.yaml` doesn't load, the engine would fall back to its
packaged defaults, and so to Claude Code. For a run whose slot names no runtime itself,
`resolve` refuses instead if this vault has a local model consented to, or if the consent
record can't be read. When the engine can't resolve a runtime, for that or any other reason,
the runner decides (`scout_skip_unresolved_local` in `scripts/scout-lock.sh`). It reads the name
set for the run as text, in the engine's order: `SCOUT_AGENT_RUNTIME`, the slot,
`agent_runtimes.default`. It reads lines, not YAML, so with a local model consented to for this
vault, finding no name it knows means "can't tell", and the run is skipped.

| What happened | Local model consented to for this vault | Not consented to |
|---|---|---|
| The slot's id is a misspelling of the local one (`claude-code-locl`), or an older engine doesn't know it | Skipped | Skipped |
| `scout-config.yaml` doesn't load and the slot names no runtime | Skipped | Claude Code, as before |
| `schedule.yaml` doesn't load, and the slot's runtime can't be read as text (a YAML merge key, a value on the next line) | Skipped | Claude Code, as before |
| Another unknown id (`claude-code-2`) | Skipped | Claude Code, as before |
| Another runtime's name, or a slot that says `claude-code` | Claude Code, as before | Claude Code, as before |

Where the engine can't resolve the runtime, a name that reads like the local one is skipped with or
without consent, `agent_runtimes.default` included.

So with local consent a slot meant for Claude Code can be skipped until the file can be read. A
consent record that can't be read counts as consent here. The consent is looked up for this
vault, not for the machine. The table is about a run that started: by hand, or from a schedule
the engine could read then (see "Settings" for a `schedule.yaml` it refuses).

## What a local run doesn't have

- **claude.ai connectors.** They come with the owner's Claude sign-in, which this session
  never uses. MCP servers configured on the machine still load. This is why only
  research runs may use it.
- **WebSearch.** Claude Code leaves the search to the server its model requests go to. A local
  server that runs none answers with the model's own text, and Claude Code hands that back as
  "Web search results", with no error. Seen with Claude Code 2.1.358 and a stand-in server,
  in a subagent too. With the flag the tool isn't offered, and a call to it is an error. A
  server that does run searches (Ollama may, through its own service) loses them here too.
  WebFetch gets the page itself and stays.
- **Metered model calls in a Lab experiment.** They are refused (above).
- **Most of the runner's environment.** See the allowlist above.
- **A cost.** Nobody is billed for it. The run's usage row keeps its tokens and records $0 with
  `cost_kind: "unpriced"`, whatever price Claude Code put in the transcript, so the budget
  check, a retry's cap and the usage totals ignore it. The daily token ceiling counts it.
- **A managed server.** Scout doesn't start, stop or size the model server.

## Open questions

1. **Permission mode.** The launch keeps `--permission-mode auto` so it matches the flags
   the gate probe proves. Auto mode is documented for Claude models only. With a local
   endpoint its classifier requests go to the local server too, and whether they return
   usable verdicts is untested. If auto mode is unavailable, `-p` denies anything that
   needs approval, which fails closed. A first live test did not finish (the machine was
   overloaded), so this is unresolved.
2. **One server and one model per vault.** Two slots can't use two local models. Nothing
   needs that yet.
3. **Tool-list size.** A real vault's MCP tool list may not fit a 40–65k-token window.
   Tool search may help; it is untested with an unknown model ID.
4. **Default timeout.** 45 minutes (90 for research) of awake time may be too short for a
   local model. The owner can raise it with `scoutctl agent-runtime set-limit`.
5. **Run templates** still pass `--max-budget-usd` and name `SCOUT_AGENT_BIN` as claude;
   the adapter ignores the cap.
6. **A real model.** Nothing here has been tried with one: not a scheduled run, not a full eval
   scenario. How Claude Code treats its settings files, `--settings` and the subagent setting is
   taken from its documentation.

## Testing

- `tests/unit/test_agent_runtime_claude_code_local.py`: registration, settings, model
  names, the launch line, the environment `exec` builds and refuses, the settings files that
  refuse a run, the refusal rule, the server's answers (from a stand-in on loopback), and the
  commands the runners call.
- `tests/integration/test_runner_agent_runtime.py`: the runners' skips, one of them with the
  engine's real resolver, and a server that stops before the session.
- `tests/integration/test_claude_with_retry_headless_auth.py`, `test_run_outcome.py`: no Claude
  token in a local run, and its errors aren't Claude's.
- `tests/unit/test_lab_meter.py`, `test_lab_runner_offkernel.py`, `test_lab_runs_edges.py`: no
  metered call in a local run, attached or detached.
- `tests/unit/test_run_cost.py`: a local run is unpriced and the budget check ignores it.
- `tests/unit/test_eval_shim.py`: the local eval session's environment, the dummy-key
  guard, and non-loopback endpoints refused.
- All of these use stand-ins for the server and for `claude`.
