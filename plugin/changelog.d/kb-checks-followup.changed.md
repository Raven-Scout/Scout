- `scoutctl kb lint`'s lossless check covers the notes `kb git show` would show, and ends with exit code 3 for any other.
- `scoutctl sandbox note-reads shadow` counts reads of the meetings folders (`meetings/` and
  `action-items/meeting-prep/`) too. For each run it saves how many reads there were, by kind of store and by file or
  listing, along with the run's id and times, a status and fixed reasons (one can include an error's type), and the
  names of programs installed in the Mac's usual program folders (anything else is `other`, and any Python is
  `python`). It never saves a path, a note's name or a command.
- In a scheduled run, the hooks' questions about a note's label no longer wait for a free place among the run's own `kb`
  commands.
