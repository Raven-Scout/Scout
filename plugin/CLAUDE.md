# CLAUDE.md

Working notes for AI agents in this repo (the Python Scout engine/plugin).

**Run local tests under the shared build lock:** from `engine/`,
`../../scripts/build-lock.py -- nice -n 10 .venv/bin/python -m pytest <paths> -q`.
See "Running tests locally" in the root `CLAUDE.md`; the old
`until mkdir ~/.scout-worktrees/.build-lock …` line is retired.

## Fixtures must be anonymized — this repo and its two siblings are public

Scout runs against a real person's vault, so anything lifted from it into a
fixture or an inline test string **must be scrubbed before it lands**. All three
Scout repos — this one, `Scout` (desktop), and `scout-iOS-app` — are public.

- **No real identifiers.** Strip company/product names, real coworker names, real
  Linear IDs, GitHub repos, and Slack workspaces/channels. Use the shared
  stand-ins so fixtures stay internally consistent:
  - People: `Alex` / `Priya` / `Sam`; comment author `alex`.
  - Linear: `PROJ-1234` (neutral prefixes like `OPS-`, `DESK-` for variety) —
    never the real team prefixes (`AI-`, `KAI-`, `ST-`, …).
  - GitHub: `example-org/<repo>`.
  - Slack: `acme-co.slack.com/archives/C0123456789/p1700000000000000`.
  - Vendors/products: a generic noun, not the brand.
- **Anonymize content, not structure.** Keep the tokens the parser is tested on
  (synthetic `[#TAG]` prefixes, `**bold**`, `_(italic)_`, `[[wikilinks]]`,
  ` — ` separators, `` `code` ``). Only swap the words around them.
- **Don't hardcode personal config in source.** The Linear deep-link workspace is
  read from `SCOUT_LINEAR_WORKSPACE` (default `your-workspace`), not baked in;
  keep new connector/workspace specifics config- or env-driven the same way.
- **Preserve legitimate attribution** — NOT leaks, leave them: `pyproject` authors,
  `.claude-plugin/marketplace.json` / `plugin.json` owner, `LICENSE`, and the
  project's own `github.com/<org>/…` URLs (including the self-update URL).

### `parser-corpus.json` is ONE byte-identical file across the plugin and every client

`engine/tests/fixtures/contract/parser-corpus.json` is the **canonical** copy. The
macOS app's copy is in this monorepo (`apps/macos/ScoutTests/Fixtures/parser-corpus.json`,
compared byte-for-byte by `contract.yml`); `scout-iOS-app` vendors another in its
own repo. Both are checksum-guarded on the Python and Swift sides — so you cannot
edit just one copy. On any change (anonymizing counts):

1. Edit the corpus here; keep every `expected` field consistent with the parser
   (`pytest tests/unit/test_parser_contract.py` is the judge).
2. Update BOTH checksum guards to the new `shasum -a 256` of the file:
   - `EXPECTED_SHA256` in `engine/tests/unit/test_parser_corpus_checksum.py`
   - `canonicalSHA256` in `apps/macos/ScoutTests/ActionItems/ParserContractTests.swift`
     (from the repo root)
3. Copy it over the app's copy, from the repo root:
   `cp plugin/engine/tests/fixtures/contract/parser-corpus.json apps/macos/ScoutTests/Fixtures/parser-corpus.json`
   — and into `ScoutMobileTests/Fixtures/parser-corpus.json` in `Raven-Scout/scout-iOS-app`
   (a separate repo; nothing here fails if that copy drifts).
4. Verify: `pytest tests/unit/test_parser_contract.py tests/unit/test_parser_corpus_checksum.py`,
   the app's `ParserContractTests`, and scout-iOS's `ParserContractTests`. The plugin
   and app changes land in ONE commit — each checksum guard fails the moment the
   corpus changes without it.

### `privacy-corpus.json` is checksum-guarded, and the Agnes indexer runs it too

`engine/tests/fixtures/contract/privacy-corpus.json` holds `{path, frontmatter_text,
policy_overlay, expected_label}` cases (#453). `tests/unit/test_privacy_corpus.py` asserts
`classify(...)` reproduces every `expected_label`, so `scout/kb/privacy.py` is the judge. It has no
app copy, but the Agnes indexer runs the same file against its own classifier, so a label change
is a contract change. On any edit: keep the file at 2-space indent, sorted keys, trailing newline;
set `EXPECTED_SHA256` in that test to the new `shasum -a 256`; regenerate
`scout/privacy.snapshot.json` if the policy moved (`python -m scout.scripts.privacy_snapshot`);
all in ONE commit, and tell the indexer owners.

`engine/tests/fixtures/contract/doctor-run-health.json`, `engine/tests/fixtures/contract/usage-summary.json`, `engine/tests/fixtures/contract/protection-status.json` (`scoutctl protection status --json`), `engine/tests/fixtures/contract/run-ledger.json` (`scoutctl runs --json`), `engine/tests/fixtures/contract/delegate-status.json` (`scoutctl delegate status --json`), `engine/tests/fixtures/contract/inbox-review.json` (`scoutctl inbox review … --json`), `engine/tests/fixtures/contract/claude-auth.json` (`scoutctl auth status | sign-in | verify | clear --json`), `engine/tests/fixtures/contract/run-progress.alive` (the `scoutctl progress watch` line), `engine/tests/fixtures/contract/kb-usage.json` (`scoutctl kb usage --json`; its app copy lands with the first client) and `engine/tests/fixtures/contract/resolve-prompt.json` (`scoutctl health resolve-prompt <kind> <key> --json`) are generated contract fixtures with app byte copies too — regenerate them with `SCOUT_REGEN_CONTRACT=1`, never by hand; see the root `CLAUDE.md`.

## A behavioural rule in `phases/` gets an eval seed

A PR that adds or changes a behavioural rule in `phases/` should also add or
update a seed in an eval scenario (`engine/tests/eval/scenarios/`) and the check
that scores it (`engine/tests/eval/harness/checks/`), or say in the PR why not.
This is a nudge (the PR template asks), not a gate. Model-backed runs are local
only, on your own Claude login: `scripts/eval.sh run|compare|compare-models` (spec:
`docs/superpowers/specs/2026-10-12-eval-harness-design.md`). CI runs the
harness's tier-0 tests and never starts a model. `scripts/eval.sh kb-gate` (one
session of `scenarios/kb-front-page/`) is the KB-writing release gate: the
maintainer runs it before merging a release PR. A change to how runs write
project pages should keep `tests/unit/test_eval_kb_gate.py`'s golden cases honest.

## A new environment variable goes in the registry

Every environment variable the engine, hooks, run scripts (`templates/`), run prompts and the macOS app's
Swift read is listed
in `engine/scout/env_registry.py` (a standard or another program's variable in `EXTERNAL`).
`tests/unit/test_env_registry.py` fails when code reads one that isn't listed, or the registry lists one
nothing reads. After changing it, from `engine/` run `python -m scout.scripts.env_reference` to
regenerate `docs/reference/environment.md` (in the repo root's `docs/`), and commit both.
