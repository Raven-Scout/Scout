- The KB-writing gate's eval allowlist now admits a leading `cd <vault>` (exactly the vault the session
  already runs in, never another folder), so a first command like `cd <vault>` then `git log` is no
  longer refused and the session no longer stops there (#615). Each refused call in a void report now
  carries its `shape` (the programs it ran and the operators between them, such as
  `cd <vault> ; git && git ; grep | head`), the gate's message names refused shell calls by that shape,
  and the report writes the vault's path as `<vault>` and the home folder as `~`, so a report pasted
  into a release PR names no path on the maintainer's machine.
