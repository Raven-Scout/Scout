- **`scoutctl query`: other agents can ask Scout** (`engine/scout/kb/agent_query.py`). Codex, Gemini CLI,
  Antigravity, Claude Code outside the plugin or any agent that runs a command calls
  `scoutctl query info|search|get|related --as <agent>` and gets one versioned JSON envelope back
  (`schema_version` 1; `--text` for people; exit 0 found, 1 nothing, 2 a bad call, 3 refused). `search`
  ranks notes by plain words, `get` returns one note by name, alias or path with its freshness, and
  `related` follows typed relationships. It reads only through the labelled `scoutctl kb` reads: an agent
  listed under `privacy.delegates` sees what that delegate may, any other agent sees what scout-ask sees
  outside the vault (no private, local-only or shared-in note), and `SCOUT_READER` in the agent's
  environment can only be narrowed. The vault comes from configuration, never the cwd. Every call is
  audited with the agent's name (a new `agent` key in `.scout-logs/kb-reads.jsonl`). Guide:
  `docs/query-cli.md` at the repository root.
