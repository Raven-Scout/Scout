- **If you run `scoutctl mcp serve --accounts`:** set `git config core.symlinks false` in each account's clone before
  you upgrade, or the server refuses the accounts file. `scoutctl mcp check-accounts <file>` says which clone lacks
  it, and `docs/mcp-server.md` says how to replace links a clone already has. Nothing changes for a server with one
  vault.
