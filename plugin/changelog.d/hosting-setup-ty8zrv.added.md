- **Host several people's vaults in one container** (`engine/deploy/mcp/accounts.sh`, `compose.accounts.yaml`,
  `fly.accounts.toml.example`). `accounts` as the container's command clones each person's mirror, keeps it current and
  serves it with `scoutctl mcp serve --accounts`. `scout-mcp-accounts` also applies a new accounts file, checks that
  every mirror still syncs, and makes and restores a backup. The guide, with a cost estimate, is `docs/hosting.md` in
  the repository. The image now has ripgrep, so searches there are faster.
