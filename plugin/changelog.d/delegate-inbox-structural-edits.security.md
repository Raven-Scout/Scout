- An agent's note edit can no longer change a note's markup. Accepting one (and proposing one over MCP) now
  checks the note with every edit made: an edit's `old` may not touch an owner directive, a comment, a code
  block, a link, an HTML tag, a task's tag or a callout; two edits may not touch; and the edits together may add
  or remove no markup. Before, three adjacent edits, none holding a marker, could write a working owner
  directive into a note, and one edit could make a checked task with the note's own `- `.
- Agent text (observations, comments, note edits) may no longer hold raw HTML tags or autolinks, ``` or ~~~,
  `scout: user:` or a callout's `[!`, also in full-width forms. A proposal taken before this rule that breaks it
  is recorded refused by the next `inbox apply`, never accepted. `scoutctl inbox review audit` counts accepted
  agent text that holds such markup (ids and kinds only, never the text).
- A note edit may target only notes under `knowledge-base/` `projects/`, `people/`, `topics/`, `sources/` and
  `ontology/entities/`, never Scout's own records, and only a note no one but you and that agent reads: one that
  is shared (a shared file, a federation scope), someone else's, an agent's own, or read by another agent is
  refused. The review list and the accept output say who reads the note.
- Commits the delegate inbox makes (`inbox: …`) are in their own lane in the changes map, so accepted agent text
  holding a marker line no longer counts as your inline comment or your engagement.
- Over MCP, every refused note edit gets one answer, judged only on the lines the agent is shown, so no answer
  tells it what a line it can't see holds.
