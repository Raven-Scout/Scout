- **Updating Scout's MCP server on a Mac no longer leaves it stopped** (`engine/deploy/mcp/mac-setup.sh`). The script
  stopped the old server and started the new one at once. When macOS was still shutting the old one down, it refused with
  "Bootstrap failed: 5: Input/output error" and no server ran. The script now keeps trying for up to 30 seconds, and
  if that isn't enough, prints the command that starts it.
