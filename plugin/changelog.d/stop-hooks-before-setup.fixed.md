- **No error after every turn before Scout is set up** (`engine/bin/scoutctl`). With the plugin installed and setup not
  run yet, both Stop hooks ended each Claude Code turn with "No module named 'scout'", in every folder. They now leave
  quietly until Scout is set up. In a Scout run, or when the engine goes missing after setup, they still report it.
