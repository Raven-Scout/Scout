- **`scoutctl replay play FILE` plays a recorded demo run back in about 20 seconds** (`engine/scout/replay/`):
  the connectors the run read, the knowledge-base claims it wrote (with the marker the run gave each one, or how
  many sources the line cites), what it sent to the review queue, how the daily list changed, its commit, and any
  call that failed. `--svg PATH` writes the same replay as a looping, self-contained animated SVG, and `--force`
  replaces a file that exists. `scoutctl replay record --eval-result DIR -o FILE` makes the recording from a run
  of the eval harness, which works on invented data, and refuses a folder that isn't one.
- **The eval harness's `replay-demo` scenario** (`engine/tests/eval/scenarios/replay-demo/`): the
  `kb-front-page` day plus one source conflict, the run behind the README's replay. Eval vaults now carry
  the fixture's git identity, so a run's own commit lands instead of failing with "Author identity unknown".
