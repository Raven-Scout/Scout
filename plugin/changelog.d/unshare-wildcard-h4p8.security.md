- **`scoutctl kb unshare` no longer lets a wildcard entry share what it just stopped** (`engine/scout/kb/share.py`).
  With an entry such as `knowledge-base/projects/*/**` written by hand further down `federation_defaults`, unsharing
  a folder could drop the entry that kept that folder out, so the wildcard shared its notes with the people it names,
  and the command didn't say so. The entry now stays as an exclusion, and an unshare that would give any note to
  someone new is refused. If you wrote such an entry, `scoutctl kb shares` lists what is shared now. A folder with a
  `[` in its name can be unshared too.
