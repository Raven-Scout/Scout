- Run `/scout-update` to get the new run wrapper, which turns off git's configured credential helpers, password prompts
  and ssh in a scheduled run. Anything fetched from a private Git repository inside a run with your git sign-in stops
  working there: private submodules, private plugin marketplaces, git-lfs files, and an MCP server that fetches its own
  code each time it starts. Fetch or install these before the run; for an MCP server, point its command at the installed
  copy.
