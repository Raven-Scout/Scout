- **One MCP server can serve one vault per account** (`scoutctl mcp serve --accounts <file>` or
  `SCOUT_MCP_ACCOUNTS`; `engine/scout/mcp_accounts.py`). An accounts file names each account's vault, its
  agents' inbox clones and their token hashes, with optional `expires` and `revoked`. Each token reads only
  its own account's vault: every call takes its vault, environment and inbox from the token, the server's
  kept answers are keyed by account and vault, vaults may not overlap, and a hash may belong to one token
  only. An account's vault must be a delegate mirror clone, read as the delegate its committed manifest
  names, and only that delegate's tokens may read it, so a whole vault is never served; the server's own
  `SCOUT_DATA_DIR`, `SCOUT_READER` and `SCOUT_INBOX_DIR` never reach an account, and proposals wait only on
  their own account's. The file is re-read when it changes, so a revocation applies to the next request; a
  file that stops loading refuses every request until it loads again, and one that isn't the server user's
  alone is refused. The state folders are hardened: an account is served only while its vault's
  `.scout-logs`, `.scout-cache` and `.scout-state` are plain folders. Accounts a reload adds get the startup
  report and the version handshake. `scoutctl mcp check-accounts <file>` checks one and says what each token
  reads. Single-vault mode (`--tokens`, `--repo`) is unchanged. Design:
  `docs/superpowers/specs/2026-12-17-mcp-vault-per-account-design.md`.
