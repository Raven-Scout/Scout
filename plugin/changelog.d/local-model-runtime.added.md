- **A scheduled run can use a model that runs on your own machine: the `claude-code-local` agent runtime**
  (`engine/scout/agent_runtimes/claude_code_local.py`, `local_endpoint.py`). It is Claude Code, with its hooks and
  the same gate probe, pointed at a model server on loopback that speaks Anthropic's Messages API (llama.cpp's
  `llama-server` does). Design: `docs/superpowers/specs/2026-12-12-local-model-runtime-design.md`.
  - Off unless you opt in: run `scoutctl privacy consent-provider local --endpoint http://127.0.0.1:<port> --model
    <name>`, and give a research slot `agent_runtime: claude-code-local` (only run kinds that read no claude.ai
    connectors may leave Claude Code). The server and the model are kept in a record runs can't write, and a run
    whose settings name another is skipped (`local_target_changed`).
  - The endpoint must be plain http on this machine. The session carries a dummy key and never your Claude sign-in,
    gets only a short list of environment variables, and uses the one model for its subagents too, which needs Claude
    Code 2.1.257 or newer. `agent-runtime exec` refuses to start anything else.
  - Only the model's traffic stays on your machine. Web tools, MCP servers and Slack or Telegram messages work as in
    any other run. Scout takes the server's word for where the model runs.
  - **It has not been tried with a real model yet**, only with stand-in servers.
  - A run is skipped when a Claude Code settings file names another server, provider or model
    (`local_settings_conflict`). That includes a default model you saved with `/model`: take it out to use a local one.
  - A run is skipped when the server isn't answering (`endpoint_unavailable`), or doesn't say that it runs the model
    on this machine (`model_not_local`): Ollama's cloud models, a proxy and a gateway are refused. Run health says
    why. Scout doesn't start the server.
  - When a run's agent runtime can't be read, the run is skipped (`local_unresolved`) if it is set to a local model,
    or may be because you consented to one for this vault. Otherwise it runs on Claude Code as before.
  - A local run has no claude.ai connectors and no spend cap, so the run timeout and daily token ceiling apply. Its
    usage row keeps the tokens and records $0, so the budget ignores it. A Lab experiment it starts can't make metered
    model calls, since those go to Anthropic. An error from its server isn't reported as a Claude login or limit.
  - A one-off run (`scoutctl schedule run-once`, `/scout-research`) uses `agent_runtimes.default`, not a slot's
    setting, and now prints which agent runtime it will use before it starts.
- **The eval harness can measure a local model** (`scripts/eval.sh run --endpoint http://127.0.0.1:<port>
  --model <name> [--timeout <seconds>]`, `compare-models --b-endpoint …`). The session runs on the synthetic
  vault as before, and is stopped unless it reports that it is on the dummy key.
