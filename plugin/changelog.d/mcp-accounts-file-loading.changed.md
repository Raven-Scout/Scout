- **An accounts file that doesn't load answers 503 until it loads** (`engine/scout/mcp_accounts.py`), and
  `scoutctl mcp check-accounts` says what is wrong with it. `scoutctl mcp serve` tries the file again when it
  changes, and every ten seconds. Its request log shows the server's own routes (`engine/scout/mcp_server.py`).
