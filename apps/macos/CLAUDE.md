# CLAUDE.md

Working notes for AI agents in this repo (the macOS desktop Scout app).

**Vocabulary and decisions:** use the terms in the root
[`CONTEXT.md`](../../CONTEXT.md) (one glossary for the plugin and the app) and
read the ADRs in [`docs/adr/`](../../docs/adr/) that touch the area you change.
A change that renames a term updates `CONTEXT.md` in the same PR; one that
reverses an ADR adds a new ADR superseding it.

## Fixtures must be anonymized — this repo and its two siblings are public

Scout runs against a real person's vault, so anything lifted from it into a
fixture or an inline test string **must be scrubbed before it lands**. All three
Scout repos — this one, `scout-iOS-app`, and `scout-plugin` — are public.

- **No real identifiers.** Strip company/product names, real coworker names, real
  Linear IDs, GitHub repos, and Slack workspaces/channels. Use the shared
  stand-ins so fixtures stay internally consistent:
  - People: `Alex` / `Priya` / `Sam`; comment/proposal author `alex` / `Alex`.
  - Linear: `PROJ-1234` (use neutral team prefixes like `OPS-`, `DESK-`, `TEAM-`
    when you need variety) — never the real team prefixes (`AI-`, `KAI-`, `ST-`, …).
  - GitHub: `example-org/<repo>`.
  - Slack: `acme-co.slack.com/archives/C0123456789/p1700000000000000`.
  - Vendors/products: a generic noun ("the demo", "the tracing job"), not the brand.
- **Anonymize content, not structure.** Keep the load-bearing *shapes* the parser
  is tested on — `[#TAG]` short-prefixes, `**bold**`, `_(italic)_`,
  `[[wikilinks]]`, ` — ` separators, `` `code` ``. Only swap the words around them.
  A `[#TAG]`'s **shape** is load-bearing; its **letters are not**. Each corpus tag
  is chosen to exercise one grammar property, so a replacement must preserve that
  property — the `_note` on each case says which:
  - `IOTA` — 4 chars, contains I and O, i.e. *not* Crockford base32 (which omits
    I/L/O/U). A replacement must also contain one of those letters.
  - `XI7391` — 6 chars, contains I; longer than the old 4-char limit.
  - `NTX` — 3 chars, no bold, no separator.
  - `7391K` — digit-led with a trailing letter, so it is not a bare GitHub ref.

  The tags themselves are invented and must stay that way. **Verify a new tag
  against the vault before using it** (see below) — the previous set (`MIRO`,
  `AI3026`, `RSM`, `5864M`) was documented here as synthetic but was not: each
  appeared in dozens to hundreds of real vault files, and `AI3026` was a real
  Linear id under the real `AI-` prefix. Replaced in #111.
- **Check a literal against the vault before trusting it.** Count *files*, and
  exclude `~/Scout/.claude/` — those are session transcripts holding copies of
  this repo's own test source, so they inflate every literal, invented ones
  included. Real identifiers land in the tens-to-hundreds once excluded;
  invented ones land at zero.

  ```bash
  grep -rIow -F -f candidates.txt ~/Scout | sort -u \
    | grep -v '/Scout/\.claude/' | awk -F: '{print $NF}' | sort | uniq -c | sort -rn
  ```

  Two traps: compare priority-shaped tokens against their siblings (`P3` scored
  224 files where `P1`/`P2` scored ~50, so it was a codename, not a priority);
  and a prefix collision is not a leak (`CC-N` here is this repo's own Control
  Center bug numbering from `docs/control-center-bugs.md`, even though `CC-` is
  also a real Linear team prefix).
- **Preserve legitimate attribution** — these are NOT leaks, leave them: the
  `pyproject`/`marketplace.json` owner, `LICENSE`, and the project's own
  `github.com/<org>/…` URLs.

### Contract fixtures are the engine's files, read from the test bundle

The JSON contracts the app decodes (`run-ledger.json`, `claude-auth.json`,
`parser-corpus.json`, … ) live in ONE place, the engine's
`plugin/engine/tests/fixtures/contract/`. The `ScoutTests` target has a
synchronized group, `ContractFixtures`, on that folder, so every file in it is
copied into the test bundle and `Bundle(for: FixtureAnchor.self).url(forResource:withExtension:)`
finds it by name (#944). `ContractFixturesTests` checks each one arrives byte for
byte. Never put a copy under `ScoutTests/Fixtures/`: Xcode refuses two resources
with one name and `contract.yml` fails on it. The generated fixtures are never
hand-edited: regenerate one from its engine test (root `CLAUDE.md` lists them),
and update this app's test expectations for it in the same commit.

`parser-corpus.json` is hand-written: edit the canonical file
(`ParserContractTests` and the plugin's `test_parser_contract.py` are the
judges), set `EXPECTED_SHA256` in
`plugin/engine/tests/unit/test_parser_corpus_checksum.py` to its new
`shasum -a 256`, and copy it into `ScoutMobileTests/Fixtures/parser-corpus.json`
in `Raven-Scout/scout-iOS-app`, which vendors a copy in its own repo and is
usually **not** checked out alongside this one. Nothing here fails if that copy
drifts. scout-iOS-app builds via **XcodeGen**, so `xcodegen generate` has to run
before its tests will build at all; if that tool is not installed, say so rather
than reporting the corpus as fully verified. Merge its PR alongside this one.

## A new environment variable goes in the registry

An environment variable the app reads (`environment["X"]`, `getenv`) is listed in
`plugin/engine/scout/env_registry.py` with the plugin's: the plugin test
`tests/unit/test_env_registry.py` scans `Scout/**/*.swift` and fails on one it doesn't list. See `plugin/CLAUDE.md`.
