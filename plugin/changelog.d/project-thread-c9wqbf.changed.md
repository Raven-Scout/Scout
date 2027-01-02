- **Setup in a terminal is clearer for somebody new** (`engine/scout/setup_wizard.py`). Tools have their usual names and
  say how to connect them, and `r` checks again without starting over. Setup asks before it continues with no tool at
  all, notices a Slack name typed instead of a member ID, starts the first briefing by default when a tool is on, and
  says where the list will be or when the first briefing comes. It no longer asks about a long-lived token, because
  runs on one can't read your claude.ai tools; `scoutctl auth setup-token` still makes one.
