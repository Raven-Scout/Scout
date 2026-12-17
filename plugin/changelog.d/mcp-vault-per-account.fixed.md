- **`changes` no longer lists a symlink as a changed note** (`scoutctl query changes` and the MCP `changes`
  tool, `engine/scout/kb/agent_query.py`), as no other verb lists or reads one: its name showed in the commit
  that added it, though never what it points at.
