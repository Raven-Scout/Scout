- **One MCP server can serve one vault per account** (`scoutctl mcp serve --accounts <file>` or
  `SCOUT_MCP_ACCOUNTS`; `engine/scout/mcp_accounts.py`). An accounts file names each account's vault, an
  optional reader cap, its agents' inbox clones and their token hashes, with optional `expires` and
  `revoked`. Each token reads only its own account's vault: every call takes its vault, environment and
  inbox from the token, the server's kept answers are keyed by account and vault, vaults may not overlap,
  and a hash may belong to one token only. The file is re-read when it changes, so a revocation applies to
  the next request, and a file that stops loading refuses every request until it loads again.
  `scoutctl mcp check-accounts <file>` checks one and says what each token reads. Single-vault mode
  (`--tokens`, `--repo`) is unchanged. Design:
  `docs/superpowers/specs/2026-12-17-mcp-vault-per-account-design.md`.
