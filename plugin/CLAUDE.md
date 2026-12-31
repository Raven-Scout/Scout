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

### `parser-corpus.json` is ONE file for the plugin and the macOS app

`engine/tests/fixtures/contract/parser-corpus.json` is the **canonical** copy, and the
only one in this monorepo: the macOS app's `ParserContractTests` read this very file
from their test bundle (#944). `scout-iOS-app` vendors a byte copy in its own repo. On
any change (anonymizing counts):

1. Edit the corpus here; keep every `expected` field consistent with the parser
   (`pytest tests/unit/test_parser_contract.py` and the app's `ParserContractTests`
   are the judges).
2. Set `EXPECTED_SHA256` in `engine/tests/unit/test_parser_corpus_checksum.py` to the
   new `shasum -a 256` of the file. That pin exists for the iOS copy: it is what makes
   a corpus change here notice that one.
3. Copy it into `ScoutMobileTests/Fixtures/parser-corpus.json` in
   `Raven-Scout/scout-iOS-app` (a separate repo; nothing here fails if that copy drifts).
4. Verify: `pytest tests/unit/test_parser_contract.py tests/unit/test_parser_corpus_checksum.py`,
   the app's `ParserContractTests` (app-ci runs them on any change to the corpus), and
   scout-iOS's `ParserContractTests`. A parser change on both sides lands in ONE commit.

### `privacy-corpus.json` is checksum-guarded, and the Agnes indexer runs it too

`engine/tests/fixtures/contract/privacy-corpus.json` holds `{path, frontmatter_text,
policy_overlay, expected_label}` cases (#453). `tests/unit/test_privacy_corpus.py` asserts
`classify(...)` reproduces every `expected_label`, so `scout/kb/privacy.py` is the judge. It has no
app copy, but the Agnes indexer runs the same file against its own classifier, so a label change
is a contract change. On any edit: keep the file at 2-space indent, sorted keys, trailing newline;
set `EXPECTED_SHA256` in that test to the new `shasum -a 256`; regenerate
`scout/privacy.snapshot.json` if the policy moved (`python -m scout.scripts.privacy_snapshot`);
all in ONE commit, and tell the indexer owners.

Every other file in `engine/tests/fixtures/contract/` except `topic-board-files.json` is a generated contract fixture (`doctor-run-health.json`, `run-ledger.json`, `claude-auth.json`, …; the full list is in the root `CLAUDE.md`). The macOS app's tests read them from their bundle, so there is no app copy to update: regenerate a fixture with `SCOUT_REGEN_CONTRACT=1` from its test, never by hand, and `contract.yml` fails if one is stale.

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

## A rule may also need a line in `phases/short/`

A vault can run on the short instructions (`instructions.short`, `scoutctl phases use-short`). They have their own text,
`phases/short/*.md`, and don't follow the full phases by themselves. When you add or change a rule that every run of a
kind needs, or a privacy rule, change the short text too, in as few words as you can. If code can check the rule, add a
check instead (`scoutctl action-items precommit`). If code can find what the run must not miss, add a part to
`scoutctl pre-session start-list` (`engine/scout/start_list.py`). A rule for a rarer job needs nothing: the run reads
it with `scoutctl phases show <name>`. `tests/unit/test_short_instructions.py` pins the size and what must stay.

## A new environment variable goes in the registry

Every environment variable the engine, hooks, run scripts (`templates/`), run prompts and the macOS app's
Swift read is listed
in `engine/scout/env_registry.py` (a standard or another program's variable in `EXTERNAL`).
`tests/unit/test_env_registry.py` fails when code reads one that isn't listed, or the registry lists one
nothing reads. After changing it, from `engine/` run `python -m scout.scripts.env_reference` to
regenerate `docs/reference/environment.md` (in the repo root's `docs/`), and commit both.
