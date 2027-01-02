# Knowledge-graph dynamics: analysis scripts

The code behind [`../knowledge-graph-dynamics.html`](../knowledge-graph-dynamics.html).
It replays a git-tracked Obsidian vault commit by commit and measures its `[[wikilink]]`
graph over time. It only reads the vault (`git log`, `git cat-file`) and never writes to it.

```bash
python3 replay.py /path/to/vault /tmp/kg --ref main   # daily snapshots + per-commit churn
python3 analyze.py /tmp/kg                            # growth, hubs, communities, attachment, survival
python3 extras.py /path/to/vault /tmp/kg --ref main   # note roles, typed ontology layer, link thrash
python3 deep.py /path/to/vault /tmp/kg --ref main     # centrality, degree tail, robustness, orphan absorption
python3 draw.py /tmp/kg                               # graph layouts for the drawings
cp /tmp/kg/public_layout.json data/
python3 figures.py data article.template.html ../knowledge-graph-dynamics.html
```

Requires `networkx`, `numpy`, `scipy`, `scikit-learn` and `PyYAML`. The replay takes about
half an hour on a vault with 5,000 commits. The other steps take a few minutes each.

The `METHOD` string in `replay.py` documents how links are parsed and resolved. The scripts
assume Scout's vault layout: notes under `knowledge-base/`, and commit messages prefixed
with the run type. For another vault, adjust `KB`, `run_kind()` and `extras.role()`.

What `deep.py` adds: PageRank, betweenness (undirected and directed), HITS, k-core, the
bow-tie decomposition, a discrete power-law fit to the degree tail with a lognormal
comparison, targeted against random node removal, algebraic connectivity and the cut it
implies, the time from a note's creation to its first inbound link, and how often notes are
revised. Betweenness is sampled, and every random step uses a fixed seed.

`draw.py` lays the graph out with ForceAtlas2 at four dates and writes positions, kinds and
links with no names or paths, in shuffled order. The article uses 2026-04-13, 2026-09-30,
2026-11-24 and 2026-12-31.

`analyze.py`, `extras.py` and `deep.py` write `private*.json` files with real note paths
alongside the public numbers. Keep the output directory out of any public repository.
`data/` holds only the aggregate numbers the article uses: kinds of note, entity types and
counts, no note names. There, the three smallest scheduled run types are merged into
`other-scheduled`.
