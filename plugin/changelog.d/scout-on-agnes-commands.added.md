- **`scoutctl hosted prepare` gets a briefing on Agnes ready** (`engine/scout/hosted/prepare.py`). An agent there runs it
  on a clone of your notes, one step per call (`check`, `context`, `kb-filter`, `assemble`), and each step answers with
  one line of JSON. `check` says in plain words when the run can't start: notes from a newer Scout, no `timezone` in
  `scout-config.yaml`, or something missing from the clone or the sandbox. The other steps write the agent's
  instructions, the open tasks, the notes that are out of date and the version of the notes to an output folder. Only
  trial runs exist so far, and they change nothing in your notes.
