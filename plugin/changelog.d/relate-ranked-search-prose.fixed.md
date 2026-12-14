- With the RelateDB backend, ranked search now treats its query as plain words. Before, the query went to the
  full-text parser as written, and prose such as the action-items text the session-context precompute uses as its
  hint (a `Morning:` field prefix, a `+`, parentheses, brackets) was refused as query syntax. That made the graph
  context fall back to the files backend, which is much slower on a large vault. The query is now lower-cased and
  reduced to its distinct words (at most 64), which the index ORs, matching how the files backend ranks
  (`engine/scout/kb/relate_backend.py`).
