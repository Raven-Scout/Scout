- **An agent's note in a differently capitalised `from-agents/` folder no longer reaches delegates**
  (`engine/scout/kb/privacy.py`, `engine/scout/kb/ontology.py`, `engine/scout/kb/outbound.py`). The check that
  keeps an agent's unpromoted text from every delegate matched `knowledge-base/from-agents/` case-sensitively,
  while the check that hides it from autonomous runs ignored case. So on a case-sensitive disk (a Linux mirror
  or server) a note under `knowledge-base/From-Agents/…` was hidden from autonomous runs but shown to listed
  delegates and to `elsewhere`. Both now ignore case, as does the `[from-agent]` mark, the graph's
  no-entity rule and the outbound check's private-terms rule. The classifier version goes to 8, so cached
  labels rebuild.
