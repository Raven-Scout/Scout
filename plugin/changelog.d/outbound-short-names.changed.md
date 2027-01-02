- The check before a shared write also recognises a private file by its path when its name is under four characters:
  from the last two segments up (`people/sam`), or by its file name at the vault root (`sam.md`). The short name alone
  is never matched.
- `kb lint` follows the same rule, so it blocks a commit, yours included, that adds such a path to a shared file. A
  shared symlink whose target spells one is blocked too, as for a longer name, where a link of yours that leaves its
  share otherwise gets a warning.
