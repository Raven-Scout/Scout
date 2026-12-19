- **`changes` no longer lists a path that is a symlink in the vault** (`scoutctl query changes` and the MCP
  `changes` tool, `engine/scout/kb/agent_query.py`), as no other verb lists or reads one. It judges the vault
  as it is now, not the commit that changed the path.
