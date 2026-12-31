- **Health turns red when git can't read the vault's newest commit, branch or index** (`vault.git_damaged`), which a
  power cut or a full disk can cause. Until now every later run started and was paid for, no commit succeeded, and
  nothing said why. The notes are untouched; Scout only reports it.
