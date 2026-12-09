- The KB-writing gate's eval allowlist now admits a leading `cd <vault>` (exactly the vault the session
  already runs in, never another folder), so a first command like `cd <vault>` then `git log` is no
  longer refused and the session no longer stops there (#615). Each refused call in a void report now
  carries its `shape`: only the programs it ran and the operators between them, such as
  `cd <vault> ; git && git ; grep | head`, with any other `cd` target written as `<dir>`, a program
  named by a path as `<path>` and an unparseable command as `…`. The gate's message names refused shell
  calls by that shape. The report writes the vault's path as `<vault>` and the home folder as `~` (in
  `result_dir` and in each denial's `input`); `input` is still the command's text, up to 300 characters.
