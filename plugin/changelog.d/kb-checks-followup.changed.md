- `scoutctl kb lint`'s lossless check covers the notes `kb git show` would show, and ends with exit code 3 for any other.
- `scoutctl sandbox note-reads shadow` counts reads of the meetings folders (`meetings/` and
  `action-items/meeting-prep/`) too.
- In a scheduled run, the hooks' questions about a note's label no longer wait for a free place among the run's own `kb`
  commands.
