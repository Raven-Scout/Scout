- **A run on a local model no longer gets made-up web search results** (`engine/scout/agent_runtimes/claude_code_local.py`).
  Claude Code leaves a web search to the server its model runs on. A local server that runs none answered with the
  model's own text, which came back as real results with no error. A `claude-code-local` run and its subagents now go
  without WebSearch, also on a server that could search. WebFetch, MCP servers and messages work as before, and so
  do runs on Claude.
