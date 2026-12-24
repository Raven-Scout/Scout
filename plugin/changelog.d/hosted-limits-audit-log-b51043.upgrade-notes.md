- `scoutctl mcp serve --accounts` now needs a folder it can write for its log of calls: `audit` beside the accounts file.
  If that folder is read-only, name another with `--audit-dir` or `SCOUT_MCP_AUDIT_DIR`, or the server won't start.
