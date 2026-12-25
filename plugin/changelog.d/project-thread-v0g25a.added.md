- **`scoutctl mcp status [--json]` lists the MCP servers running on this machine** (`engine/scout/mcp_handshake.py`,
  #897): each one's port, vault and engine version, and whether that is still the vault's engine, with the fix when
  it isn't. It skips files left by stopped servers and never shows a token.
