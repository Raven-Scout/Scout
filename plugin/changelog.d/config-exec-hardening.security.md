- **The vault's settings files are handled more strictly** (`engine/scout/kb/hook_paths.py`,
  `engine/scout/scripts/bootstrap.py`). `scout-config.yaml` and the two connector-probe files join the protected files
  only you and Scout's own commands change; a scheduled run can still read them. Names, paths and the budget are written
  into the generated runner scripts exactly as you typed them, and an upgrade stops with a clear message if the budget
  isn't a plain number.
