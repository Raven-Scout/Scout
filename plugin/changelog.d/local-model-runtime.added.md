- **A scheduled run can use a model that runs on your own machine: the `claude-code-local` agent runtime**
  (`engine/scout/agent_runtimes/claude_code_local.py`, `local_endpoint.py`). It is Claude Code, with its
  hooks and the same gate probe, pointed at a model server on loopback that speaks Anthropic's Messages API
  (llama.cpp's `llama-server` does). Off unless you opt in: set `agent_runtimes.claude-code-local.endpoint`
  and `.model` in `scout-config.yaml`, run `scoutctl privacy consent-provider local`, and give a research slot
  `agent_runtime: claude-code-local` (only run kinds that read no claude.ai connectors may leave Claude Code). The endpoint must be plain http on this machine; the session carries a
  dummy key and never your Claude sign-in, and `agent-runtime exec` refuses to start anything else. A local
  run has no spend cap, so the run timeout and daily token ceiling apply, and it has no claude.ai
  connectors. A run is skipped (`endpoint_unavailable`) when the server isn't answering. Scout doesn't start
  the server. Design: `docs/superpowers/specs/2026-12-12-local-model-runtime-design.md`.
- **The eval harness can measure a local model** (`scripts/eval.sh run --endpoint http://127.0.0.1:<port>
  --model <name> [--timeout <seconds>]`, `compare-models --b-endpoint …`). The session runs on the synthetic
  vault as before, and is stopped unless it reports that it is on the dummy key.
