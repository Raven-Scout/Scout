- **`scoutctl hosted prepare` gets a briefing on Agnes ready** (`engine/scout/hosted/prepare.py`). An agent there runs it
  on a clone of your notes, one step per call (`check`, `context`, `kb-filter`, `assemble`), and each step answers with
  one line of JSON. `check` says in plain words when the run can't start: notes from a newer Scout, no usable `timezone`
  in `scout-config.yaml`, a `privacy:` block written twice there, something missing from the clone or the sandbox, or a
  file in the clone that your privacy settings keep on your computer. The other steps write the agent's instructions, the open tasks, the notes that are
  out of date and the version of the notes to an output folder outside the notes, where they replace only their own
  files. A warning names each task, project or person note they could not use, and another says when
  `privacy.sync_only` leaves part of the notes at home. Only trial runs exist so far, and they change nothing in your
  notes.
- **`scoutctl hosted finish` checks the briefing an agent wrote on Agnes and makes the posts from it**
  (`engine/scout/hosted/finish.py`). It names everything that has to be corrected at once: a source without an entry in
  `sources.json`, one that could not be read and isn't in a `Not read:` line at the start of the briefing, a text that is too long for
  a post, or an open item of your previous list whose tag is missing from the new one. An item may be left out only when
  its task is muted, and the answer names it. An open item without a tag is looked for by its title; since the title may
  have been reworded, the last post names what wasn't found, and nothing is refused. When all is right, it writes the briefing as the first post and the list as the
  next ones, split between items, with the version of your notes at the end. A refusal leaves no post from an earlier try.
- **A plugin that lets your agent on Agnes write the briefing: `scout-on-agnes`** (`agnes/skills/scout-briefing/`). It
  has one skill, which clones your notes, runs the commands above and posts the result, and brings the engine as one
  file that needs no installation. Each release adds a build of it to the branch `agnes-plugin`, which an Agnes admin
  registers by commit id; the README says how, under "Briefings written by Agnes".
- **`scoutctl doctor` names a list setting that isn't a list**: a `connectors.enabled` or `privacy.local_only_add` in
  `scout-config.yaml` with another kind of value (`engine/scout/typed_config.py`).
