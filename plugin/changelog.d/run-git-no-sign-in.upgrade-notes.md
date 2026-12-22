- Run `/scout-update` to get the new run wrapper, which stops a scheduled run's git from using your sign-in. If one of
  your MCP servers fetches its own code from a private Git repository each time it starts, install that server first and
  point its command at the installed copy: in a scheduled run that fetch no longer signs in.
