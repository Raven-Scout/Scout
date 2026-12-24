- **Each account on a hosted Scout MCP server has limits, and a log of its calls** (`engine/scout/mcp_limits.py`,
  `engine/scout/mcp_audit.py`). With `scoutctl mcp serve --accounts`, an account gets 120 requests a minute, 2 reads
  at once and 60 proposals an hour, so one busy client can't crowd out the others. A `limits` block in the
  accounts file changes them, for every account or for one. The server also keeps one log per account of who
  called which tool, when and what came of it, never what was asked or what a note says. It is in `audit`
  beside the accounts file, or in `--audit-dir` (`SCOUT_MCP_AUDIT_DIR`). A server with one vault works as before.
  See `docs/mcp-server.md`.
