- **`scoutctl replay` plays a real run back in about 20 seconds** (`engine/scout/replay/`). It replays
  your latest run that finished and made a commit: the connectors it read, the knowledge-base claims it
  wrote (with the marker the run gave each one, or how many sources the line cites), what it sent to the
  review queue, how the daily list changed, and the commit. `--svg PATH` writes the same replay as a
  looping, self-contained animated SVG; `replay record -o FILE` and `replay play FILE` save and play an
  events file. Search queries, message bodies, command arguments and `personal/` notes never appear in a
  replay, and it is labelled "your vault", not with the folder's name. Claim lines, note names, item titles
  and commit subjects do appear, so `--svg` reminds you to read the file before you share it.
- **The eval harness's `replay-demo` scenario** (`engine/tests/eval/scenarios/replay-demo/`): the
  `kb-front-page` day plus one source conflict, the run behind the README's replay. Eval vaults now carry
  the fixture's git identity, so a run's own commit lands instead of failing with "Author identity unknown".
