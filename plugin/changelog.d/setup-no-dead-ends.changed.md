- **`scoutctl connectors detect` tells a tool nobody connected from one it couldn't check**
  (`engine/scout/scripts/connector_detect.py`). A tool missing from `claude mcp list` is now `not_connected`; `unknown` is
  kept for when Claude Code gave no answer. The setup wizard says "not connected in Claude yet" beside it.
