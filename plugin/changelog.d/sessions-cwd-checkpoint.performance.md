- **An unchanged session index build no longer opens CLI-only transcripts for their head**
  (`engine/scout/sessions/transcript.py`, `engine/scout/sessions/index.py`, #368). A CLI-only
  session's recorded cwd and custom title now come from the transcript parse's own bytes and are
  kept in the transcript cache's checkpoint, which resumes them on a grown transcript and resolves
  them again when the head is rewritten. The project-directory precedence is unchanged: the `cwd`
  that encodes to the project-dir name, then a known directory, then the first `cwd`, then the
  decoded dir name. The transcript cache moves to version 3, so the first build after the upgrade
  parses every in-window transcript once. `BuildStats` counts any head still read on its own as
  `cli_only_heads_read`.
