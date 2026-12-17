- **Scheduled runs can edit files again inside the OS sandbox** (`engine/scout/kb/hook_paths.py`). Since v0.18.36
  the run's profile denies even the metadata of the note index's folder (`~/.local/state/scout/scout-note-index`),
  and building the protected paths asked whether that folder is a directory with `Path.is_dir`, which raises on
  that refusal. Once the owner's engine had made the folder, kb-read-gate blocked every Edit and Write and most Bash
  calls in a run ("could not check this call (PermissionError)"), and `scoutctl kb edit` exited 70 with an internal
  error. The check now reads an unreadable root as not a directory and goes by its name (no suffix: a folder);
  the run still can't read or list the folder.
