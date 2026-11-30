- **Groundwork for Codex CLI and Gemini CLI as run runtimes** (`engine/scout/agent_runtimes/codex.py`,
  `gemini.py`). Each adapter knows where its CLI lives, its version, the launch line a scheduled run would
  use, its model ids and how it fails; codex also reads `codex login status`. Neither is registered, so no
  run can choose them yet: they join with their gate translation, probe and sandbox carve-out (findings §8.3).
