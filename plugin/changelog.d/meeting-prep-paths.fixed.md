- **Meeting prep reads the list of tracked meetings that setup creates** (`phases/core/meeting-prep.md`, #169). It
  looked in `knowledge-base/meetings/`, which setup never creates, instead of `meetings/`, so a briefing could miss
  the tracked meetings and the session files already there. A new test fails when a phase, skill, template or
  command names a meetings path setup doesn't create.
