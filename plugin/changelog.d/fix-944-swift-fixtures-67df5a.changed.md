- **The macOS app's tests read the engine's contract fixtures, not copies of them** (#944;
  `engine/tests/fixtures/contract/`). The app's test target bundles that folder, so its 18 byte copies under
  `ScoutTests/Fixtures/`, the Swift checksum pin on `parser-corpus.json` and `contract.yml`'s fifteen per-copy
  compare steps are gone. A contract change is now: change the builder, regenerate the fixture with
  `SCOUT_REGEN_CONTRACT=1`, commit it with any app test it moves. `contract.yml` regenerates every fixture and
  fails if one is stale or if a copy reappears under `apps/`, and app-ci runs on any change to the folder.
  `EXPECTED_SHA256` for the parser corpus stays, for scout-iOS-app's copy.
