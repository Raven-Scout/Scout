- `scoutctl sandbox note-reads shadow` counts how scheduled runs read the vault's notes outside `scoutctl kb`, on
  macOS, without refusing any read. It is off by default. The counts name programs and kinds of folder, never a note,
  and `scoutctl sandbox note-reads` shows them. They are a minimum, since macOS doesn't report every read. While it is
  on, macOS's system log on your Mac holds the names of the notes read; scheduled runs can't read that log.
  It adds about a second to a run; if counting isn't ready in 10 seconds, the run starts without it.
