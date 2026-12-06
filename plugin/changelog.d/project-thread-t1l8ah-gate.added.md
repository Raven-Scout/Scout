- **Scout's gates for Codex CLI and Gemini CLI** (`scoutctl hook pre-tool --agent-runtime codex|gemini`).
  One pre-tool hook turns each CLI's tool call into Claude Code's terms and runs the same MCP, outbound and
  knowledge-base gates on it. A scheduled run's unknown tools and sub-agents are denied, a direct read of a
  KB note points at `scoutctl kb read`, and every failure denies. Neither runtime is registered yet, so no run
  uses them; installing the hook block comes with registration (findings §8.4).
- **A fake-model probe for both** (`python -m scout.agent_runtimes.hook_probe codex|gemini`): it runs the CLI
  with a run's own flags against a scripted local endpoint, with no model and no spend, and passes only when
  Scout's gate denies the probe's read of a canary note.
