- **A vault eval harness** (`engine/tests/eval/harness/vault_eval/`, run with `scripts/eval.sh vault-eval-*`).
  It measures whether Scout's notes help an agent answer questions about the owner's work, against the raw
  sources the notes came from. Five arms answer each item headlessly on the owner's Claude login: N (notes),
  S (raw sources), NS (both), G (both plus the RelateDB graph verbs) and K (one-shot BM25 passages). A judge
  grades each answer against gold facts, a report gives paired differences with intervals, and the plan's
  pre-registered rules decide nothing until the items, models and thresholds are frozen in a manifest.
  - `vault-eval-export` writes raw Granola, Slack, Gmail, Linear and GitHub records to an owner-only folder,
    and `vault-eval-corpus` builds one corpus per cut point with nothing dated after the cut.
  - `vault-eval-check`, `vault-eval-apply-labels`, `vault-eval-answer-sheet` and `vault-eval-freeze` cover
    the item checks, the owner's audit, judge calibration and the freeze.
  - Every open decision is a setting with a suggested default (`vault-eval-config` prints them), and the
    report lists the settings it ran with. Items, exports and results are refused inside this repo.
- **Track R's headless session is a reusable function** (`run_headless_session` in
  `engine/tests/eval/harness/track_r_runner.py`), which the vault eval shares.
