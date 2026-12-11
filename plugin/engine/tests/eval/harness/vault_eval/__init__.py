"""The Scout vault eval: notes vs raw sources vs both vs graph vs a keyword baseline.

Plan: the "Scout vault eval plan" doc. The question is whether an agent answers the
owner's real work questions better from Scout's notes plus the raw sources than from
the raw sources alone, by a margin frozen before the run.

Everything built from a real vault (raw exports, items, gold answers, transcripts,
per-item scores) stays in an owner-only folder outside any repository: every writer
here calls :func:`tests.eval.harness.track_r_golden.refuse_public_repo_destination`
and writes ``0700`` directories and ``0600`` files. Only the code, an anonymized
fixture and aggregate numbers ever leave the owner's computer.

Modules:

- :mod:`.config`: the run's settings, with the plan's suggested defaults for each open decision.
- :mod:`.items`: the question format, loader and owner-only writer.
- :mod:`.corpus`: the raw-source record format, per-cut corpus builder and reference index.
- :mod:`.export`: the raw-source export that runs on the owner's computer.
- :mod:`.arms`: the five arms (N, S, NS, G, K) and their corpus mounts.
- :mod:`.bm25`: the one-shot keyword baseline's retrieval (pure).
- :mod:`.judge`: the blind judge (model or heuristic).
- :mod:`.runner`: interleaved sessions over items, models and arms.
- :mod:`.report`: per-arm summaries, paired comparisons and the pre-registered rules.
- :mod:`.manifest`: freezing items, models and thresholds before the first full run.

Scoring itself is pure and lives in :mod:`tests.eval.harness.checks.vault_eval`.
"""
