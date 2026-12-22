- **An agent's note in a differently capitalised `from-agents/` folder no longer reaches delegates**
  (`engine/scout/kb/privacy.py`, `engine/scout/kb/ontology.py`, `engine/scout/kb/outbound.py`). The check that
  keeps an agent's unpromoted text from every delegate matched `knowledge-base/from-agents/` case-sensitively,
  while the check that hides it from autonomous runs ignored case. So where the folder on disk was named, say,
  `knowledge-base/From-Agents/`, on macOS or Linux, a note in it that the owner hadn't promoted was shown to
  listed delegates and to `elsewhere`. Both now ignore case, as does the `[from-agent]` mark, the graph's
  no-entity rule and the outbound check's private-terms rule. Such a note's published label also no longer
  carries a `federation-ceiling` warning, the same as in `from-agents/`. The classifier version goes to 8, so
  cached labels rebuild.
- **A delegate's `never` glob with a `?` also hides a differently capitalised path whose matching letter has a
  longer case-folded form** (`engine/scout/kb/privacy.py`), such as `stra?e` and `Straße`.
