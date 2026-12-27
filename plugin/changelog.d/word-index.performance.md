- **Search by the owner's own agent answers from a word index** (`engine/scout/kb/word_index.py`, #940).
  `scoutctl query search` and the MCP `search` read every note in scope on each call. For the owner's own agent
  (`profile: owner`, trusted) they now read a note once and again only when it changes. Searches make the index and
  keep it up themselves, so there is nothing to set up: a first search that runs out of time answers with what it has
  (`partial`), and the server goes on by itself. The index is one owner-only file per vault and agent on this computer,
  outside the vault, that no run can open. It holds the words, paths and titles of the notes that agent may see, not their text, and
  a note that is deleted or hidden is cleared from it. Any other agent's search is unchanged.
