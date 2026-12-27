- **`scoutctl mcp serve --accounts` follows no link in the vaults it hosts** (`engine/scout/kb/hosted.py`,
  `engine/scout/mcp_accounts.py`, #1156). An accounts file loads only when git checks out no links in each account's
  clone (`core.symlinks=false`), and the kb read log, the privacy index, the relate cache and the shared-reads ledger
  open their folder in a hosted vault without following links. A server with one vault works as before.
