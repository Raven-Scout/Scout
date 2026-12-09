- **Vault maintenance: colour codes no longer get a path outside the vault into the report** (#966). When
  `git gc --auto` fails, the report repeats git's last line unless it names a path outside the vault. A
  `pre-auto-gc` hook that prints in bold or colour puts an escape code right before its path, and the code's
  last letter made the path read as a relative one, so it was repeated as it came. Escape codes are now taken
  out first: colour and cursor codes, window titles, and terminal links with their targets. They no longer
  reach the report or the log either, and a closing colour reset on a line of its own is no longer mistaken
  for git's last line. A code that is cut short takes the rest of its line with it. The one-byte form of a
  code is read too when it comes as a bare byte that is not UTF-8; other such bytes still show as `�`.
  - Reading git's message no longer takes time that grows with the square of a line's length. A line of 40,000
    `~` took over ten seconds, after git had ended and with the run's lock still held; a line of a million
    characters now takes under a second.
