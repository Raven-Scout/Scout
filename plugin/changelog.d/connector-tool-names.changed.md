- **The check before a connector write recognises tool names in any spelling, including Linear's new ones**
  (`hooks/hooks.json`, `hooks/prefilter.sh`, `engine/scout/hooks/outbound_gate.py`). A tool counts as a read when its
  name says so: its first word, after a service's name, is a read verb (`list_issues`, `ListIssues`, `list-issues`)
  and no other word writes (`get_or_create_channel`). The whole names `related`, `links` and `info` are reads too.
  Every other tool's input is checked for private notes, whatever its name. In your own sessions, tools that only act
  inside the desktop app or draw on your screen give no warning.
