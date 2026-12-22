- **A scheduled run can use a model that runs on your own machine: the `claude-code-local` agent runtime**
  (`engine/scout/agent_runtimes/claude_code_local.py`, `local_endpoint.py`). It is Claude Code, with its hooks and
  the same gate probe, pointed at a model server on loopback that speaks Anthropic's Messages API (llama.cpp's
  `llama-server` does). Design: `docs/superpowers/specs/2026-12-12-local-model-runtime-design.md`.
  - Off unless you opt in: run `scoutctl privacy consent-provider local --endpoint http://127.0.0.1:<port> --model
    <name>`, and give a research slot `agent_runtime: claude-code-local` (only run kinds that read no claude.ai
    connectors may leave Claude Code). The server and the model are kept in a record runs can't write, and a run
    whose settings name another is skipped (`local_target_changed`).
  - The endpoint must be plain http on this machine. The session carries a dummy key and never your Claude sign-in,
    and `agent-runtime exec` refuses to start anything else.
  - A run is skipped when the server isn't answering (`endpoint_unavailable`), or doesn't say that it runs the model
    on this machine (`model_not_local`): Ollama's cloud models, a proxy and a gateway are refused. Run health says
    why. Scout doesn't start the server.
  - A slot set to a local model never moves to Claude Code when its runtime can't be resolved: the run is skipped
    (`local_unresolved`).
  - A local run has no claude.ai connectors and no spend cap, so the run timeout and daily token ceiling apply. Its
    usage row keeps the tokens and records $0, so the budget ignores it.
- **The eval harness can measure a local model** (`scripts/eval.sh run --endpoint http://127.0.0.1:<port>
  --model <name> [--timeout <seconds>]`, `compare-models --b-endpoint …`). The session runs on the synthetic
  vault as before, and is stopped unless it reports that it is on the dummy key.
