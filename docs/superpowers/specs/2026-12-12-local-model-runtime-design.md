# Local-model runtime: Claude Code on a model server on this machine

**Status:** draft for the owner's review · **Date:** 2026-12-12
**Builds on:** [runtime-agnostic design](2026-11-13-runtime-agnostic-design.md) (§8: agent runtimes, tiers, consent, run limits) and the [eval harness](2026-10-12-eval-harness-design.md)

## Intent

Some scheduled runs could use an open-weights model that runs on the owner's own Mac. The
vault's text then never leaves the machine through the model, and the run costs nothing per
token. This adds a second agent runtime, `claude-code-local`, so a slot can be pointed at a
local model, and it extends the eval harness so a local model can be measured on the
synthetic vault before any live slot uses it.

The harness stays Claude Code. Its hooks are where Scout's privacy gates live, and a model
server that speaks Anthropic's Messages API (llama.cpp's `llama-server` does) is enough for
Claude Code to drive it through `ANTHROPIC_BASE_URL`. No new agent CLI has to be probed.

## What ships

1. **`claude-code-local`**, a registered runtime (`scout/agent_runtimes/claude_code_local.py`).
   It subclasses the `claude-code` adapter: same binary, same permission flags, same gate
   probe. Three things differ:
   - The session's environment names a loopback endpoint and a dummy key
     (`scout/agent_runtimes/local_endpoint.py`).
   - There is no `--max-budget-usd`. Claude Code prices a model it doesn't know with made-up
     numbers, so the adapter drops the `budget_cap` and `cost_estimate` capabilities. The
     run timeout and the daily token ceiling (§8.6) apply by default instead.
   - The model name is free-form (the name the server serves it under). A Claude alias or
     ID is refused, so a slot meant for `claude-code` can't run here by accident.
2. **Eval harness:** `eval.sh run` takes `--endpoint`, `--model` and `--timeout`;
   `compare-models` takes `--b-endpoint`. A local session must report that it runs on the
   dummy key, or it is stopped.

## Settings

```yaml
agent_runtimes:
  claude-code-local:
    endpoint: http://127.0.0.1:9931   # required; plain http on loopback only
    model: inkling-2-mini             # required here, on the slot, or in SCOUT_MODEL
    context_tokens: 65536             # optional; else the server's /props answer
```

A slot opts in with `agent_runtime: claude-code-local` in `.scout-state/schedule.yaml`.
Nothing changes for a vault that doesn't.

`context_tokens` becomes `CLAUDE_CODE_MAX_CONTEXT_TOKENS`. Without it Claude Code assumes a
much larger window than a local server has, and overruns it.

## Privacy rules: the two changes that need the owner's decision

Both rules are keyed on the registered id (`registry.LOCAL_RUNTIMES`), never on what an
adapter says about itself. That is the same rule `ANTHROPIC_RUNTIMES` already follows.

### 1. The session's environment (`exec.launch_env`)

A non-Anthropic runtime gets a short allowlist of the runner's environment, because its CLI
is another vendor's. A local runtime's CLI is Claude Code, so it keeps the runner's
environment as `claude-code` does, with these removed: every `ANTHROPIC_*` variable,
`CLAUDE_CODE_OAUTH_TOKEN` and every `CLAUDE_CODE_USE_*` provider switch. The adapter then
adds the loopback endpoint, the dummy key, every provider switch set to `0`, empty proxy
variables and the gate probe's "no side traffic" settings.

`exec` then checks the finished environment itself (`local_endpoint.check_session_env`):
the endpoint must be plain http on loopback, the key must be the dummy, and no Claude token
may be present. If not, nothing starts (exit 3). As for `claude-code`, only the `claude` CLI may
be started this way, never another binary passed as `--bin`.

### 2. The refusal rule (`check.evaluate`)

- **Consent is still required.** The provider id is `local`, so a run is refused
  (`provider_not_consented`) until the owner runs `scoutctl privacy consent-provider local`.
  The record lives outside the vault, where a run can't write it, so a run can't switch a
  later run to a local model on its own.
- **`local_only_unenforced` doesn't apply.** That rule exists because local-only paths
  can't yet be kept from another provider. A model on this machine is not another
  provider, so there is nothing to keep back.
- **New code `endpoint_unavailable`.** A scheduled run is skipped when the settings are
  wrong or the server doesn't answer `GET /v1/models`. A stopped server is one skipped run,
  not a row of failed retries.

The other rules are unchanged and apply as they do to any runtime that isn't Anthropic's:

- The gate probe must have passed for this `claude`, or the run is refused (`tier_too_low`).
- Only a run kind that reads no claude.ai connectors may use it (`mode_needs_connectors`).
  Today that is research runs.
- `agent-runtime exec` starts it only inside Scout's write sandbox, and asks `check` again.

## What a local run doesn't have

- **claude.ai connectors.** They come with the owner's Claude sign-in, which this session
  never uses. MCP servers configured on the machine still load. This is why only
  research runs may use it.
- **A real cost figure.** The usage rows count tokens; any dollar amount is not meaningful.
- **A managed server.** Scout doesn't start, stop or size the model server.

## Open questions

1. **Permission mode.** The launch keeps `--permission-mode auto` so it matches the flags
   the gate probe proves. Auto mode is documented for Claude models only. With a local
   endpoint its classifier requests go to the local server too, and whether they return
   usable verdicts is untested. If auto mode is unavailable, `-p` denies anything that
   needs approval, which fails closed. A first live test did not finish (the machine was
   overloaded), so this is unresolved.
2. **The endpoint is in a file a run can write.** A run could repoint
   `agent_runtimes.claude-code-local.endpoint` at another loopback port. It can't leave
   loopback, but a local proxy listening there could forward elsewhere. Moving the endpoint
   into the owner-only record next to the consent would close this.
3. **Tool-list size.** A real vault's MCP tool list may not fit a 40–65k-token window.
   Tool search may help; it is untested with an unknown model ID.
4. **Default timeout.** 45 minutes (90 for research) of awake time may be too short for a
   local model. The owner can raise it with `scoutctl agent-runtime set-limit`.
5. **Run templates** still pass `--max-budget-usd` and name `SCOUT_AGENT_BIN` as claude;
   the adapter ignores the cap. How the retry wrapper's budget bookkeeping treats a run
   with no price has not been checked.

## Testing

- `tests/unit/test_agent_runtime_claude_code_local.py`: registration, settings, model
  names, the launch line, the environment `exec` builds and refuses, the refusal rule, the
  server ping, and the commands the runners call.
- `tests/unit/test_eval_shim.py`: the local eval session's environment, the dummy-key
  guard, and non-loopback endpoints refused.
- Not yet run: a full eval scenario against a live local model.
