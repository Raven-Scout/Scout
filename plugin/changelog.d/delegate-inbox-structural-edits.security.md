- An agent's note edit can no longer change a note's markup or the owner's text around it. Accepting one (and
  proposing one over MCP) now checks the note with every edit made. An edit may not lie inside, overlap or
  contain the frontmatter, an owner directive, a comment, a code block, a `scout: user:`, tag, callout or link
  definition line, a link, an HTML tag or a checkbox. An unclosed one runs to the end of the note. Two edits may
  not touch, and every markup token must end up where the edits moved it, compared position by position. Before,
  three adjacent edits, none holding a marker, could write a working owner directive into a note. One edit could
  reword the owner's directive, delete it, or delete its closer, or make a checked task out of the note's own
  `- `.
- Agent text (observations, comments, note edits) may no longer hold raw HTML tags or autolinks, ``` or ~~~,
  `scout: user:`, a callout's `[!`, `]:` or `][` anywhere, or a line starting with `[`. Link definitions are
  hidden when rendered but read raw by runs, and their labels may span lines or escape a bracket. A note edit's
  text also holds no backtick or backslash, and fenced code, indented code and HTML blocks end where a
  CommonMark parser ends them. An edit that would change the note's structure, as the app's reader parses it
  (tables, strikethrough and bare links included), is refused: it can't make or dissolve a code or HTML block,
  a table, a list or a heading, even from the blank line above it, nor redirect or disable a bare link. Agent text may
  hold no web address (`http:`, `https:`, `www.`, `//host`, `mailto:`), since the app's reader links them (an
  observation's `source` may still cite one), nor a line of only `---` or `...`, which could end a frontmatter. Full-width forms count too. A proposal taken before this rule that breaks it is recorded refused
  by the next `inbox apply`, never accepted. `scoutctl inbox review audit` counts accepted agent text that holds
  such markup, as ids and kinds only, never the text.
- A note edit may target only notes under `knowledge-base/` `projects/`, `people/`, `topics/`, `sources/` and
  `ontology/entities/`. Notes named like Scout's own record files (session log, review and research queues,
  mistake audit, connector health, channels, lab, change map, decision logs, nav history, archives, and the
  files kb-lint's `log_globs` lists) are refused at any depth. So is any note that
  anyone but you and that agent reads: a shared file, a federation scope, someone else's note, an agent's own
  note, or a note another agent reads. The review list and the accept output say who reads the note.
- An accepted observation's `about` is no longer a private search term. Before, it became the private note's
  title, so an agent could redact any entity it named from every agent's mirror and get your outbound text
  naming it refused. New notes get the title `Observation <ULID>` and keep `about` under its own key, and an
  agent note's name, aliases and title are no longer private terms, so notes accepted earlier are fixed without
  being rewritten. `inbox review audit` counts them.
- Commits the delegate inbox makes (`inbox: …`) are in their own `agent_accepted` lane in the changes map, so
  accepted agent text holding a marker line no longer counts as your inline comment or your engagement. A run's
  commit stays in its run's lane whatever its subject says. Agents' `changes` read such a commit's subject as
  "edited", never the proposal or your decision.
- Over MCP, every refused note edit gets one answer, judged only on the lines the agent is shown, so no answer
  tells it what a line it can't see holds.
- Checking a note edit needs markdown-it-py with linkify-it-py in the engine's venv (`markdown-it-py[linkify]`, a
  new dependency). An existing editable venv doesn't pick it up from a `git pull`: until it does, every agent
  note edit is refused at accept, and `scoutctl bootstrap doctor` warns with the fix. `/scout-update` now runs
  `scripts/install-venv.sh --if-stale`, which installs a missing declared dependency in place (keeping what
  else the venv holds), and says so when it can't (offline, say); to fix a venv by hand, run
  `bash <plugin-root>/scripts/install-venv.sh --if-stale`. The Scout MCP server has its own venv
  (`~/.scout-mcp`), which the doctor can't see: there, without the parser, `propose_note_edit` answers
  `server_incomplete` and asks for the server to be reinstalled.
