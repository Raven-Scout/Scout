- **A mistake in a private note's header no longer leaves its names unprotected** (`engine/scout/yaml_safe.py`,
  `engine/scout/kb/{privacy,outbound,unaccepted,shared_reads}.py`). A note whose header isn't valid YAML is private,
  and its name, aliases and title are kept out of other notes and of what Scout sends. In 0.19.0 that held only for
  the lines before the mistake (0.19.0's notes said "even when its header can't be read"); in earlier versions, for
  none of them. Now a mistake such as `title: Q3: Falcon`, an unclosed quote or a key indented too far costs no other
  line, and the text on the line with the mistake counts too. `scoutctl kb lint` still names the note, so fix the header.
  Agents' copies of the vault are made again after the update.
