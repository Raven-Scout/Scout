# Daily Briefing, Slice 4: Contract Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The prototype elements that slices 1 to 3 left out for lack of a fixed shape in the files get one, or
are derived from what the files already say: a Prep link written with an escaped pipe resolves, the Daily
Briefing header says which run updated the day, rows carry "New today" / "Changed today", a due label and a
space chip, the page has a space filter, and the Meetings table has one header and a closed status list. Where a
new rule needs old files to match, the latest historical files are migrated in the vault worktree only, from a
list the owner confirms.

**Architecture:** Four of the six elements need no new contract: the app derives them from text the runs
already write (the Run notes footer, the previous day's file, the `due <date>` body rule). Two get phase text:
the Meetings table (`plugin/phases/core/meeting-prep.md`) and `space:` in the context note's frontmatter
(`plugin/phases/core/action-items.md`). Two rules are shared across languages and pinned on both sides: table
cell splitting (`table_cells` in `scout/action_items/render.py` and `splitTableCells` in the app, mirror tests
over one case list) and the due date (`past_due.parse_due` ported to Swift, pinned by a new `expected.due` in
`parser-corpus.json`). Everything the app adds is read off the main actor and handed to rows through one
environment value, `BriefingRowFacts`. The app writes nothing to the vault for any of this.

**Tech Stack:** Swift 6, SwiftUI, Swift Testing (`@Test`, `#expect`), the app's design system (`DS.*`,
`DSPill`, `SpaceChip`, `EditorialSegmentedControl`); Python 3 engine (`plugin/engine`, pytest); phase Markdown
under `plugin/phases/`; the eval harness's tier-0 checks (`plugin/engine/tests/eval/harness/checks/`).

**Spec:** The research map `.superpowers/sdd/contract-slice-map.md` (sections 3 to 6, 8a, 9 and the ranking),
`design/app-redesign/engine-work.md` ("A space on every action item", "Due labels", the "New today" and
"updated by" notes) and the prototype `design/app-redesign/prototype/index.html` (`#spaces`, `spChip`, `vis`,
the row template with `.due`, `.due.soft` and `.new`, `.pastday .new`, the item page's Details `<dt>Due</dt>`,
the day list's `sub:'updated by the 07:30 briefing'`).

## What the map got wrong or left out (checked against the code, 2026-12-11)

The map's main claims hold: `render.py` splits on every pipe (`parse`, the `TABLE_ROW_RE` branch);
`splitTableCells` keeps `[[a|b]]` together but splits on `\|` (pinned by `MeetingRowTests.escapedPipeStillSplits`);
`FirstWikilink` then reads `slug/2026-12-08\` with the backslash; `parse_due`/`_DUE` are as described and not in
the corpus; no engine code or phase writes `_(carried in from ...)_`; the footer's first entry carries the slot
key in all files of the vault worktree; the vault worktree has 44 `\|prep]]` and 20 `|prep]]`, 31 files with the
exact four-column header, no `space:` in any note, and a note for each of the 25 open action items of 12-07.
Corrections:

1. **A third Swift table reader.** `MarkdownBodyBlock.tableCells` (slice 3, meeting Prep and Synthesis) already
   reads `\|` as a literal pipe by substituting it before `splitTableCells`. The map names only the parser's and
   the registry's readers.
2. `MeetingsCatalog.registry` unescapes after splitting at about line 172, not 160. It works today only because
   the escaped pipe it meets sits inside `[[...]]`.
3. `layout_migrate._cells` splits on unescaped pipes but also splits inside `[[a|b]]` and keeps `\|` raw in the
   cell. It is not a model to share; this plan leaves it alone (Decision 3).
4. **The prototype hides both badges on earlier days**, by CSS (`.pastday .new{display:none}`, both badges use
   `.new`), not only the "new" items in `vis`.
5. **The prototype's red due label cannot be copied.** `ColorMeaningGuardTests.urgentRedFiles` reserves the
   urgent red for urgency (Decision 11).
6. **Three engine writers create context notes** without the phase: `fit.py` (`backfill`, a note made when
   lines move out of the daily file), `retitle.py` `_new_note` and `context_notes.render_note`. None knows a
   space (Decision 18).
7. `_NON_COMMENT_AUTHORS` lives in `scout/action_items/_common.py`.
8. The guard suites are eleven now, not eight: `BannerStyleGuardTests`, `RawMarkupGuardTests` and
   `TypeRoleGuardTests` were added after slice 3's list.
9. `**Lane:**` appears in 32 notes in all (23 of the recently touched ones); 5 of them read
   `personal (SVJ ...)`, so "personal" in a Lane line does not mean the `personal` space.

## What this slice leaves alone

- **Key facts grid and dated timeline on the action item page.** Old context notes hold their facts and history
  as prose; turning that into `## Key facts` and `## Timeline` needs a judgment per note, which a script cannot
  make. A later slice can let runs converge on touch.
- **Space display names** ("HOA" for `svj`). Needs a `label` per space in `scout-config.yaml`, the layout JSON
  and its fixture, and the app's first runtime call of `scoutctl vault layout`; and the names are the owner's
  word. The app keeps `MeetingsCatalog.spaceLabel` ("Svj").
- **Digest colon or dash rewrite.** The app already reads both (`DigestContent.fileLine`), and runs write the
  colon 25 to 2; rewriting history buys nothing on screen.
- **"since Tue" on Watching rows** (from `waiting on <who> since <date>`) and **due times** ("before standup").
  Not in this slice's list; the first has a parser, the second no field.
- **A status derived from the clock** for a meeting row whose Status cell is blank (Decision 13).
- **The space chip on Board cards and Workstreams rows**, and a resolved `space` in
  `scoutctl action-items list --json` for scout-iOS.
- **Deadlines written as prose** (`pay within 8 days`) and `due Sun 2026-12-06` (weekday before an ISO date):
  no due label; no migration (Decision 9).
- **Meeting tables in history.** The daily files of the last 14 days have none; older tables keep their shapes
  and the app reads them leniently.
- **The scout-iOS-app copy of `parser-corpus.json`.** It lives in another repository; see the open question at
  the end.
- Any edit under `apps/macos/Scout/Meetings/` or `apps/macos/Scout/KnowledgeBase/` (another agent works there
  now). Code there may be called, not changed.

## Global Constraints

- Branch `claude/daily-briefing-slice-1` in the worktree
  `/Users/esner/Projects/raven-scout/.claude/worktrees/app-redesign-review-ba3cab`. No push, no PR.
- **Line numbers are hints only. Find each place by the symbol named.**
- **Do not edit** `apps/macos/Scout/Meetings/` or `apps/macos/Scout/KnowledgeBase/`. If a build fails in a file
  there that the task did not touch, it is the other agent's work in progress: wait and build again, never fix it.
- **Contract artifacts are generated or edited only by the root `CLAUDE.md` recipe.** `parser-corpus.json`: edit
  the canonical `plugin/engine/tests/fixtures/contract/parser-corpus.json`, set `EXPECTED_SHA256`
  (`plugin/engine/tests/unit/test_parser_corpus_checksum.py`) and `canonicalSHA256`
  (`apps/macos/ScoutTests/ActionItems/ParserContractTests.swift`) to its new `shasum -a 256`, `cp` it to
  `apps/macos/ScoutTests/Fixtures/parser-corpus.json`, all in ONE commit. Never hand-edit a `*.snapshot.json` or
  another generated fixture.
- **A change touching `plugin/` and `apps/` lands as ONE commit** (Tasks 1, 4, 5, 6).
- **Fixtures and test strings are anonymized** with the shared stand-ins: Alex, Priya, Sam, `PROJ-1234`,
  `example-org/<repo>`, series slugs `platform-standup`, `priya-1-1`, `board-call`, spaces `work`, `personal`,
  `svj` (a space key, not a name). A new `[#TAG]` is invented and checked against the vault before use (count
  files, excluding `~/Scout/.claude/`, per `apps/macos/CLAUDE.md`); it must land at zero.
- **No em-dashes** in new UI text, comments, tests, phase text, changelog or commit messages. Where a test needs
  the phase's title separator, write it as `\u{2014}` (Swift) or `\u2014` (Python). New phase text uses a plain
  hyphen for time ranges (`HH:MM-HH:MM`) and an empty cell for "no prep".
- **Vocabulary from `CONTEXT.md`:** action item (never "task" or a bare "item" in UI text), context note, tag,
  space, daily action-items file, digest, run, slot key (never "mode" for it), meeting.
- **Design-system only in the app:** `DS.font`, `DS.Ink`, `DS.Status`, `DS.Paper`, `DSPill`, `SpaceChip`,
  `.dsTag`, `EditorialSegmentedControl`, `.plainHit`. No raw fonts, colours or system named colours. The urgent
  red (`DS.Priority.urgent`) means Urgent and nothing else.
- **The app never writes the vault for these features.** Every read is off the main actor (`.task`,
  `Task.detached`), never in a view's `body`. No `LazyVStack` in a list; nothing scroll-driven writes observed
  state.
- **Never** run `scoutctl bootstrap upgrade`, `/scout-update`, or load a launchd job. Never touch the live vault
  `/Users/esner/Scout`. Tasks 7 and 8 work only in the vault worktree
  `/Users/esner/Scout/.claude/worktrees/app-redesign-review-4b0e44` (branch `claude/app-redesign-review-4b0e44`),
  commit there, never push.
- **Engine tests** run from `plugin/engine` with `.venv/bin/python -m pytest <paths>`. If `.venv` is missing,
  create it as `plugin/engine/README.md` says (`uv venv && uv pip install -e ".[dev,full]"`). The dogfood
  checkout `~/Projects/scout-next` is used for nothing but the changelog check in Task 9.
- **App tests:** one `xcodebuild` per task, the task's suites plus the eleven guard suites, with the task's own
  derived data:

```bash
cd apps/macos && xcodebuild -scheme Scout -destination 'platform=macOS' \
  -derivedDataPath /private/tmp/claude-501/s/649803441999/scratchpad/dd-slice4-task<N> test \
  -only-testing:ScoutTests/<Suite> ... \
  -only-testing:ScoutTests/RawFontGuardTests -only-testing:ScoutTests/ButtonStyleGuardTests \
  -only-testing:ScoutTests/CardStyleGuardTests -only-testing:ScoutTests/ChipStyleGuardTests \
  -only-testing:ScoutTests/FieldStyleGuardTests -only-testing:ScoutTests/ColorMeaningGuardTests \
  -only-testing:ScoutTests/FocusContainerGuardTests -only-testing:ScoutTests/ShortcutLabelGuardTests \
  -only-testing:ScoutTests/BannerStyleGuardTests -only-testing:ScoutTests/RawMarkupGuardTests \
  -only-testing:ScoutTests/TypeRoleGuardTests
```

- Tests inject locale (`en_US_POSIX` or `en_US`), a Gregorian calendar and a time zone (`UTC` or
  `Europe/Prague`) wherever a date is parsed, formatted or compared.
- New app code goes beside its neighbours in `apps/macos/Scout/ActionItems/` (models in `Models/`, views in
  `Views/`); new tests in `apps/macos/ScoutTests/ActionItems/`. The project's folders are synchronized: new files
  join the target by themselves.
- **The prototype is the visual target** for every chip and control this slice draws (position, order, emphasis),
  in `DS.*` tokens.
- Changelog fragments only, written in Task 9: `plugin/changelog.d/daily-briefing-slice-4.<section>.md` and
  `apps/macos/changelog.d/daily-briefing-slice-4.<section>.md`. No CHANGELOG edit, no `[Unreleased]`.
- A behavioural rule added to `plugin/phases/` gets an eval seed and check, or the commit body says why not
  (`plugin/CLAUDE.md`).
- No AI attribution in commits or files.

## Review Focus

1. **A Prep link with an escaped pipe.** `[[platform-standup/2026-12-08\|prep]]` in a Meetings table resolves in
   the rail and renders as one pill in `scoutctl action-items render`; no cell shifts right in any of the three
   Swift readers or in `render.py`. Pinned in Task 1 (`anEscapedPrepLinkResolves`,
   `test_render_escaped_prep_link`, the shared rows on both sides).
2. **The corpus recipe, exactly.** Canonical file edited, both checksums set, byte copy made, one commit, and
   every corpus entry asserted for `due` on both sides (absent means null). Pinned in Task 4
   (`dueMatchesContract`, `test_due`, both checksum tests).
3. **Old files still read.** A footer without a slot key, a meetings table with `Time (CEST)`, an RSVP column or
   no Prep column, status values `✅`, `past`, `❌`, `needsAction`, a note without `space:`, a body with a prose
   deadline: each reads as before or better, never as a crash or a shifted column. Pinned in Tasks 2, 4, 5, 6.
4. **Cost on load.** At most one extra file parse per today load (the previous day's file), and at most one
   frontmatter read per tagged action item, both off the main actor, keyed so a reparse of unchanged bytes does
   not repeat them. Pinned in Task 3 (`aChangeOnlyComparesTodaysFile`) and Task 6 (`readsOnlyTheFrontmatter`).
5. **Vault safety.** The space migration writes only listed notes in the vault worktree, from the confirmed list,
   one line each, and commits there without pushing. Pinned in Task 8 (the verification step).
6. **Colour meaning.** A late or today due label uses `DS.Status.warn`, never the urgent red. Pinned by
   `ColorMeaningGuardTests` in Task 4.

---

### Task 1: Escaped pipes in table cells

Model tier: integration.

**Files:**
- Modify: `plugin/engine/scout/action_items/render.py` (new `table_cells`; `parse` uses it)
- Modify: `apps/macos/Scout/ActionItems/ActionItemsParser.swift` (`splitTableCells`)
- Modify: `plugin/phases/core/meeting-prep.md` (Step 4 template: `\|prep`, one sentence)
- Test: `plugin/engine/tests/unit/test_action_items_render.py`
- Test: `apps/macos/ScoutTests/ActionItems/MeetingRowTests.swift`

**Interfaces:**
- Produces:

```python
# scout/action_items/render.py
def table_cells(row: str) -> list[str]:
    """A Markdown table row's cells, trimmed. The outer pipes are dropped (a trailing ``\\|`` is not one); the
    row splits on ``|`` except an escaped ``\\|`` and a pipe inside a closed ``[[...]]``; ``\\|`` reads as ``|``.
    A ``[[`` with no ``]]`` after it in the row is plain text. Mirrors the app's ``splitTableCells``."""
```

```swift
/// Splits a table row's inner text (outer pipes already dropped) on `|`, except a pipe inside a closed
/// `[[...]]` and an escaped `\|`, which reads as `|` in the cell (GFM and Obsidian). Cells are not trimmed.
/// Mirrors `table_cells` in `plugin/engine/scout/action_items/render.py`.
nonisolated func splitTableCells(_ inner: String) -> [String]
```

- [ ] **Step 1: Write the shared rows on both sides.** The same six cases, as written below, in
  `test_action_items_render.py` (`TABLE_ROWS`, a full row each) and `MeetingRowTests` (`sharedRows`, the inner
  text, cells trimmed by the test):

```python
TABLE_ROWS = [
    ("| 09:30 | Platform standup | [[platform-standup/2026-12-08\\|prep]] | upcoming |",
     ["09:30", "Platform standup", "[[platform-standup/2026-12-08|prep]]", "upcoming"]),
    ("| [[a|b]] | [[c/d|e]] | upcoming |", ["[[a|b]]", "[[c/d|e]]", "upcoming"]),
    ("| a \\| b | c |", ["a | b", "c"]),
    ("| 09:30 | Standup [[plat | upcoming |", ["09:30", "Standup [[plat", "upcoming"]),
    ("| [[work/meetings/board-call/board-call\\|Board call]] | svj | board call |",
     ["[[work/meetings/board-call/board-call|Board call]]", "svj", "board call"]),
    ("| 09:30 |  | done |", ["09:30", "", "done"]),
]

@pytest.mark.parametrize(("row", "cells"), TABLE_ROWS)
def test_table_cells(row: str, cells: list[str]) -> None: ...
def test_render_escaped_prep_link() -> None:
    # a day with "## 📅 Meetings" and row 1 above: the rendered <tr> has 4 <td>, the third holds the wiki pill
    # for "platform-standup/2026-12-08" with the text "prep"
```

```swift
@Test(arguments: MeetingRowTests.sharedRows) func sharedRows(_ row: (String, [String]))   // same six cases
@Test func anEscapedPipeIsAPipe()            // splitTableCells("a \\| b | c") == ["a | b ", " c"]
                                             // (replaces escapedPipeStillSplits)
@Test func anEscapedPrepLinkResolves() throws
// through ActionItemsParser.parse: "| 09:30 | Platform standup | [[platform-standup/2026-12-08\\|prep]] | upcoming |"
// -> table.rows[0][2] == "[[platform-standup/2026-12-08|prep]]",
//    MeetingRow.rows(from:)?.first?.prepNote == "platform-standup/2026-12-08"   (Review Focus 1)
```

- [ ] **Step 2: Run both, see them fail** (Python: `table_cells` missing, render splits the link; Swift: the
  escaped cases).
- [ ] **Step 3: Implement.** Python: `table_cells` one pass over the characters, as Swift does; `parse` calls it
  for a `TABLE_ROW_RE` line and keeps the separator-row check. Swift: `splitTableCells` treats `\` followed by
  `|` as a literal pipe outside and inside a link. `MarkdownBodyBlock.tableCells` and `MeetingsCatalog.registry`
  substitute or replace `\|` themselves; with this change that is a no-op, and both stay as they are (one is in
  `Meetings/`). Leave `layout_migrate._cells` alone (Decision 3).
- [ ] **Step 4: Phase sentence.** In `meeting-prep.md` Step 4's template write the Prep cell as
  `[[meeting-slug/YYYY-MM-DD\|prep]]` and add: "In a table cell, write a wikilink's alias pipe as `\|`, as
  Obsidian does." (Task 5 rewrites the rest of Step 4; keep this sentence there.)
- [ ] **Step 5: Run** `.venv/bin/python -m pytest tests/unit/test_action_items_render.py
  tests/unit/test_action_items_render_sections.py tests/unit/test_parser_contract.py` and the app command with
  `MeetingRowTests`, `ActionItemsParserTests`, `MeetingsCatalogTests`, `MarkdownBodyBlockTests`. Pass.
- [ ] **Step 6: Commit (one commit, both subtrees).**
  `fix: a table cell's escaped pipe is a pipe, so an escaped Prep link resolves`

### Task 2: "Updated by" in the Daily Briefing header

Model tier: mechanical.

**Files:**
- Create: `apps/macos/Scout/ActionItems/Models/RunStamp.swift`
- Modify: `apps/macos/Scout/ActionItems/BriefingHeaderModel.swift` (`statusLine`)
- Modify: `apps/macos/Scout/ActionItems/ActionItemsView.swift` (`header`)
- Test: `apps/macos/ScoutTests/ActionItems/RunStampTests.swift`, `BriefingHeaderModelTests.swift`

**Interfaces:**
- Consumes: `ActionItemsDocument.sections`, `ActionSection.bullets`, `ActionItemsDay.stem(for:timeZone:)`.
- Produces:

```swift
/// The run that last wrote a daily action-items file, from the newest entry of its Run notes footer
/// (`action-items.md`: newest first, `- **YYYY-MM-DD HH:MM ...** (<slot key>, ...) ...`).
nonisolated struct RunStamp: Equatable, Sendable {
    let day: String       // "2026-12-07"
    let time: String      // "13:01", as written (the vault's clock; no zone conversion)
    let slotKey: String   // "midday-consolidation"
    /// "midday consolidation": the slot key with hyphens as spaces.
    var runName: String { get }
    /// The first live bullet of the first section whose title contains "run notes" (any case) that matches
    /// `^\*\*(\d{4}-\d{2}-\d{2}) (\d{2}:\d{2})[^*]*\*\* \(([a-z][a-z0-9-]*)`; nil when none does.
    static func latest(in sections: [ActionSection]) -> RunStamp?
}

// BriefingHeaderModel
/// "Today · Week 50 · Q4 · updated by the 13:01 midday consolidation";
/// "Earlier day · Week 49 · Q4 · last updated by the 19:06 evening consolidation";
/// with no stamp, or a stamp whose `day` is not the file's day: "... · updated 13:29" from `fileModified`.
static func statusLine(day: Date, today: Date, fileModified: Date?, run: RunStamp?,
                       calendar: Calendar, locale: Locale) -> String
```

- [ ] **Step 1: Write the tests.**

```swift
// RunStampTests
@Test func readsTheNewestEntry()
// footer bullets "**2026-12-07 13:01 → 13:2x CET** (midday-consolidation, slot fired 13:01:14) \u{2014} 0 new / ..."
// (separator as \u{2014}) then an older 07:30 entry -> day "2026-12-07", time "13:01",
// slotKey "midday-consolidation", runName "midday consolidation"
@Test func aFooterWithoutASlotKeyIsNil()     // "**2026-12-07 13:01 CET** \u{2014} 0 new" -> nil
@Test func aBulletElsewhereIsNotTheFooter()  // the same bullet under "## 📋 Scout Digest" -> nil
@Test func aCollapsedFooterIsNotRead()       // the entry only inside <details> -> nil
// BriefingHeaderModelTests
@Test func theRunThatUpdatedToday()          // == "Today · Week 50 · Q4 · updated by the 13:01 midday consolidation"
@Test func anEarlierDaySaysLastUpdated()     // == "Earlier day · Week 49 · Q4 · last updated by the 19:06 evening consolidation"
@Test func aStampFromAnotherDayFallsBack()   // stamp day 2026-12-06 on the 12-07 file -> "... · updated 13:29"
@Test func noStampUsesTheModificationTime()  // run nil -> today's existing string, unchanged
```

- [ ] **Step 2: Run, see them fail.**
- [ ] **Step 3: Implement.** `RunStamp.latest` is computed where the header is built from the loaded document
  (it walks a few bullets; no file read). The existing `statusLine(day:today:fileModified:calendar:locale:)`
  callers move to the new signature; `run: nil` keeps today's text.
- [ ] **Step 4: Run** the app command with `RunStampTests`, `BriefingHeaderModelTests`, `BriefingLayoutTests`.
  Pass.
- [ ] **Step 5: Commit.** `feat(app): the Daily Briefing header names the run that updated the day`

### Task 3: "New today" and "Changed today"

Model tier: design judgment.

**Files:**
- Create: `apps/macos/Scout/ActionItems/Models/DayChanges.swift`
- Create: `apps/macos/Scout/ActionItems/Models/BriefingRowFacts.swift`
- Modify: `apps/macos/Scout/Shell/VaultLayout.swift` (`actionItemsArchiveDir`)
- Modify: `apps/macos/ScoutTests/Engine/VaultLayoutContractTests.swift` (one pin)
- Modify: `apps/macos/Scout/ActionItems/ActionItemsView.swift` (load in `.task`, inject the environment value)
- Modify: `apps/macos/Scout/ActionItems/Views/ActionItemRow.swift` (`meta`)
- Test: `apps/macos/ScoutTests/ActionItems/DayChangesTests.swift`, `ActionItemRowTests.swift`

**Interfaces:**
- Consumes: `ActionItemsParser.parse`, `ActionItemsDay`, `ActionSection.Kind`, `ActionTask.shortPrefix`.
- Produces:

```swift
// VaultLayout; pinned to `paths.action_items_archive_dir` in the layout fixture.
static let actionItemsArchiveDir = "action-items/archive"

nonisolated enum DayChange: Equatable, Sendable { case new, changed }

nonisolated enum DayChanges {
    /// Tag -> change for each open, top-level, tagged action item in a tier section of `today` (urgent, todo,
    /// watching, personal, neutral; not focus, done, digest or meetings; first occurrence of a tag wins).
    /// New: the tag is nowhere in `previous` (any section, live or collapsed). Changed: it is, and its section
    /// kind differs, it was done there, or `foldDates(subject + " " + body)` differs. Board fields, comments,
    /// details, plan markers and the context note are not compared. `previous` nil: empty.
    static func compare(today: ActionItemsDocument, previous: ActionItemsDocument?) -> [String: DayChange]
    /// The newest `action-items-YYYY-MM-DD.md` dated before `day` in `action-items/` or
    /// `action-items/archive/`; nil when there is none.
    static func previousFile(before day: Date, scoutDirectory: URL, timeZone: TimeZone) -> URL?
    /// `stale._fold_dates` ported (`_DATE_PATTERNS`, then `_DATE_RUN_RE`): every date, time, weekday, relative
    /// day and age becomes one token; a `snoozed-until:` date is kept as written.
    static func foldDates(_ text: String) -> String
    /// Blocking: lists, reads and parses one file. Call off the main actor.
    static func load(today: ActionItemsDocument, day: Date, scoutDirectory: URL,
                     timeZone: TimeZone) -> [String: DayChange]
}

/// What the Daily Briefing knows about its rows beyond the parse, read off the main actor.
nonisolated struct BriefingRowFacts: Equatable, Sendable {
    var changes: [String: DayChange] = [:]   // by tag; empty on an earlier day
    static let none = BriefingRowFacts()
}
extension EnvironmentValues { @Entry var briefingRowFacts: BriefingRowFacts = .none }
```

- [ ] **Step 1: Write `DayChangesTests`** on two parsed fixture days (anonymized: tags `XI7391`, `IOTA`, `NTX`,
  `BBBB`, a new invented tag checked against the vault), plus a temp folder for `previousFile`.

```swift
@Test func aTagNotInThePreviousFileIsNew()          // NTX only today -> [.new]
@Test func aTagParkedInACollapsedGroupIsNotNew()    // IOTA inside <details> yesterday -> not .new
@Test func aMoveBetweenSectionsIsAChange()          // XI7391 todo -> urgent -> .changed
@Test func aReworderIsAChange()                     // body "draft the readout" -> "send the readout" -> .changed
@Test func onlyDatesMovingIsNoChange()              // "due Dec 11, 2 days late" -> "due Dec 11, 3 days late",
                                                    // "updated 07:30" -> "updated 13:01" -> no entry
@Test func fieldsAndCommentsAreNoChange()           // a new "- State: doing" and a new comment -> no entry
@Test func aReopenedActionItemIsAChange()           // done yesterday, open today -> .changed
@Test func focusCopiesAreNotCompared()              // a tag in Today's Focus only -> no entry
@Test func noPreviousFileMeansNoBadges()            // previous nil -> [:]
@Test func thePreviousFileMaySitInTheArchive()      // 12-07 in action-items/, 12-05 in archive/, day 12-08 -> 12-07;
                                                    // only 12-05 in archive -> 12-05; none -> nil
@Test func theDayItselfIsNotPrevious()              // a file for 12-08 itself is skipped
@Test func foldDatesFoldsTheEnginesForms()          // "2026-12-08 13:01", "Dec 8", "8th Dec", "Tue", "today",
                                                    // "3 working days", "12/08" each fold to one token;
                                                    // "PR #925" and "4,411 CZK" do not
```

  In `VaultLayoutContractTests`: `#expect(p["action_items_archive_dir"] == VaultLayout.actionItemsArchiveDir)`.
  In `ActionItemRowTests`: `@Test func aNewRowSaysNewToday()` and `aChangedRowSaysChangedToday()` (the row's
  accessibility text holds "New today" / "Changed today"; a row with neither holds neither).
- [ ] **Step 2: Run, see them fail.**
- [ ] **Step 3: Implement.** `ActionItemsView` loads the changes only when the displayed day is today, in a
  `.task(id:)` keyed by the published document's source URL and byte count, after the document is on screen,
  in `Task.detached`; it caches the previous document by URL and modification date so a reparse of today does
  not reparse yesterday (Review Focus 4). It injects `.environment(\.briefingRowFacts, facts)` on the list.
  `ActionItemRow.meta` reads `briefingRowFacts.changes[tag]` and draws `DSPill("New today", tone: .accent)` or
  `DSPill("Changed today", tone: .accent)` after the status, as the prototype's `.new` sits after `.due`. Rows
  outside the Daily Briefing see `.none` and draw nothing.
- [ ] **Step 4: Run** the app command with `DayChangesTests`, `ActionItemRowTests`, `VaultLayoutContractTests`,
  `ActionItemsDocumentServiceTests`. Pass.
- [ ] **Step 5: Commit.** `feat(app): rows say New today or Changed today against the previous daily file`

  Test name for Review Focus 4: add `@Test func aChangeOnlyComparesTodaysFile()` (an earlier displayed day
  yields `[:]` without listing the folder; drive `load` through a day that is not today and a folder that
  would throw on listing).

### Task 4: Due label from `due <date>`

Model tier: integration.

**Files:**
- Create: `apps/macos/Scout/ActionItems/Models/DueDate.swift`
- Modify: `plugin/engine/tests/fixtures/contract/parser-corpus.json` (canonical; `_doc`, new entries,
  `expected.due` on the two entries that have one)
- Modify: `plugin/engine/tests/unit/test_parser_contract.py` (`test_due`)
- Modify: `plugin/engine/tests/unit/test_parser_corpus_checksum.py` (`EXPECTED_SHA256`)
- Modify: `apps/macos/ScoutTests/ActionItems/ParserContractTests.swift` (`canonicalSHA256`, `Expected.due`,
  `dueMatchesContract`)
- Copy: `apps/macos/ScoutTests/Fixtures/parser-corpus.json` (byte copy, `cp`)
- Modify: `apps/macos/Scout/ActionItems/Models/BriefingRowFacts.swift` (`day`)
- Modify: `apps/macos/Scout/ActionItems/Views/ActionItemRow.swift`, `Views/ActionItemPage.swift` (`facts`)
- Test: `apps/macos/ScoutTests/ActionItems/DueDateTests.swift`, `ActionItemPageTests.swift`

**Interfaces:**
- Consumes: `scout.action_items.past_due.parse_due`, `body_of` (Python); `ActionTask.body`.
- Produces:

```swift
nonisolated enum DueDate {
    /// The first `due <date>` in `body`, by `past_due._DUE`: "due", optional "on"/"by", optional ":", then an
    /// ISO date, or a month-day or day-month form with an optional weekday before it, ordinal and year; case
    /// insensitive. A date without a year is the one nearest `near` (`past_due._closest`). Start of that day in
    /// `calendar`; nil when there is none or the date is not real.
    static func parse(_ body: String, near: Date, calendar: Calendar) -> Date?

    enum Urgency: Equatable, Sendable { case late, today, later }
    struct Label: Equatable, Sendable { let text: String; let urgency: Urgency }
    /// Relative to `day` (the displayed day, not the clock): "3 days late", "1 day late", "Today", "Tomorrow",
    /// else "Fri 18 Dec" (template "EEEdMMM" in `locale`).
    static func label(due: Date, day: Date, calendar: Calendar, locale: Locale) -> Label
}

// BriefingRowFacts gains
var day: Date? = nil   // the displayed day; nil outside the Daily Briefing (no due label)

// ActionItemPage.facts: after "Workstream", a "Due" fact whose value is `DueDate.label(...).text`.
```

- [ ] **Step 1: Corpus.** Add to `_doc` one sentence: "Optional due: `expected.due` is the action item's
  `due <date>` as `past_due.parse_due` reads the body on 2026-06-04 (ISO date, or null); an entry without it
  expects null." Add `"due": "2026-10-07"` to `one-line-item-with-prefix-and-link` and `"due": "2026-11-15"` to
  `one-line-item-no-prefix`. Add entries (invented tags, checked at zero in the vault first; full
  `short_prefix`, `subject`, `plain_subject`, `body` as the parsers give them; separators as the corpus writes
  them):

| name | body after the separator | `expected.due` |
|---|---|---|
| `due-month-day-no-year` | `due Jun 12 · → [[personal/parking-permit]]` | `"2026-06-12"` |
| `due-weekday-day-month` | `send it · due Fri, 5 Jun` | `"2026-06-05"` |
| `due-by-iso` | `due by 2026-06-30` | `"2026-06-30"` |
| `due-nearest-year` | `due Dec 30` | `"2025-12-30"` |
| `due-weekday-before-iso-unread` | `due Sun 2026-06-07` | `null` |
| `due-word-without-date` | subject `**Due diligence pack for Alex**`, body `send by Friday` | `null` |

- [ ] **Step 2: Tests on both sides.**

```python
DUE_DAY = _dt.date(2026, 6, 4)

@pytest.mark.parametrize("entry", _ENTRIES, ids=lambda e: e["name"])
def test_due(entry: dict, tmp_path: Path) -> None:
    expected = entry["expected"].get("due")
    by_line = parse_due(body_of(entry["line"]), DUE_DAY)
    by_task = parse_due(_top_task(_write(tmp_path, entry)).body, DUE_DAY)
    assert (_iso(by_line), _iso(by_task)) == (expected, expected)
```

```swift
// ParserContractTests: Expected gains `let due: String?` (decodeIfPresent; absent and null both nil)
@Test func dueMatchesContract() throws
// for every entry: DueDate.parse(task.body, near: 2026-06-04 UTC, calendar: gregorian UTC) formatted
// yyyy-MM-dd == entry.expected.due
// DueDateTests
@Test func labels()   // due 12-08 on day 12-11 -> ("3 days late", .late); 12-10 -> ("1 day late", .late);
                      // 12-11 -> ("Today", .today); 12-12 -> ("Tomorrow", .later); 12-18 -> ("Fri 18 Dec", .later)
@Test func anInvalidDateIsNil()           // "due 2026-02-30" -> nil
@Test func theFirstDueWins()              // "due 2026-12-18, was due 2026-12-01" -> 12-18
// ActionItemPageTests
@Test func factsCarryTheDue()             // labels == ["Priority", "Workstream", "Due", "Tag", ...], Due "Fri 18 Dec"
@Test func noDueNoFact()
// ActionItemRowTests
@Test func aRowShowsItsDueLabel()         // accessibility text holds "Due Fri 18 Dec"
```

- [ ] **Step 3: Checksums and copy.** From the repo root: `shasum -a 256
  plugin/engine/tests/fixtures/contract/parser-corpus.json`; set `EXPECTED_SHA256` and `canonicalSHA256` to it;
  `cp plugin/engine/tests/fixtures/contract/parser-corpus.json apps/macos/ScoutTests/Fixtures/parser-corpus.json`.
- [ ] **Step 4: Run, see the Swift side fail** (`DueDate` missing) and the Python side pass (it is the reference).
- [ ] **Step 5: Implement `DueDate`** as a port of `_MONTH`, `_WEEKDAY`, `_DATE`, `_DUE` and `_closest` (named
  groups become `(?<iso>...)` and so on in `NSRegularExpression`, compiled once). Row: `ActionItemRow.meta` draws
  the label before the badges, `Text(label.text)` in `DS.font(.caption2, ...)`, `DS.Status.warn` for `.late` and
  `.today`, `DS.Ink.p3` for `.later` (Decision 11); computed from `task.body` and `briefingRowFacts.day` once per
  body pass, not per frame. `ActionItemsView` sets `facts.day` to the displayed day. The item page computes it
  from the page's day.
- [ ] **Step 6: Run** `.venv/bin/python -m pytest tests/unit/test_parser_contract.py
  tests/unit/test_parser_corpus_checksum.py tests/unit/test_action_items_past_due.py` and the app command with
  `ParserContractTests`, `DueDateTests`, `ActionItemPageTests`, `ActionItemRowTests`. Pass.
- [ ] **Step 7: Commit (one commit: corpus, both guards, the copy, Swift).**
  `feat: due labels from due <date>, pinned in the parser corpus`

### Task 5: Meeting status, one table shape

Model tier: integration.

**Files:**
- Modify: `plugin/phases/core/meeting-prep.md` (Step 4; the meeting-synthesis step that sets status)
- Modify: `plugin/phases/core/action-items.md` (Run notes entry: `(<slot key>)`)
- Modify: `plugin/engine/tests/unit/test_phase_content_shape.py`
- Modify: `apps/macos/Scout/ActionItems/Models/MeetingRow.swift`
- Modify: `apps/macos/Scout/ActionItems/Views/BriefingRail.swift` (`isPast`, the status text)
- Test: `apps/macos/ScoutTests/ActionItems/MeetingRowTests.swift`

**Interfaces:**
- Produces:

```swift
nonisolated enum MeetingStatus: Equatable, Sendable {
    case upcoming, done, declined, cancelled
    case other(String)   // a value outside the list, shown as written
    case none            // blank, "-", "\u{2014}", or no Status column
    /// Lenient, case-insensitive: "done", "past", "completed", "✅" -> done; "declined", "❌" -> declined;
    /// "cancelled", "canceled" -> cancelled; "upcoming", "needsaction", "accepted", "tentative" -> upcoming.
    init(cell: String)
    /// "upcoming", "done", "declined", "cancelled", the raw text, or "".
    var word: String { get }
    /// done, declined or cancelled: the rail dims the row.
    var isOver: Bool { get }
}

// MeetingRow
let state: MeetingStatus
let status: String   // now `state.word`; `MeetingRef` in Meetings/ keeps reading it unchanged
/// Rows of a table with a Time and a Meeting column. Headers match by name after lowercasing, trimming and
/// dropping a trailing parenthetical ("Time (CEST)" -> "time"); Prep and Status are optional; other columns
/// (an RSVP column) are ignored. A row shorter than its Time and Meeting columns is skipped. Nil for a table
/// without both.
static func rows(from table: ActionSection.Table) -> [MeetingRow]?
```

- [ ] **Step 1: Phase text.** Rewrite `meeting-prep.md` Step 4: the section is `## 📅 Meetings` (the name
  `action-items.md`'s fixed sections give it); the header is exactly `| Time | Meeting | Prep | Status |`; Time is
  `HH:MM` or `HH:MM-HH:MM`; Prep is `[[<slug>/YYYY-MM-DD\|prep]]` or an empty cell; Status is one of `upcoming`,
  `done`, `declined` or `cancelled`, nothing else; when the calendar cannot be read the section holds one line,
  `_Calendar not read this run._`, and no table. Keep Task 1's sentence on `\|`. The meeting-synthesis step
  ("Today's Meetings table") becomes "Meetings table: set Status to `done` (or `declined` / `cancelled` as the
  calendar says)". In `action-items.md` the Run notes template's `([mode])` becomes `(<slot key>)`, because
  `CONTEXT.md` calls it that and every recent file already writes it.
- [ ] **Step 2: Pin the phase text** in `test_phase_content_shape.py`:

```python
def test_meetings_table_has_one_shape() -> None:
    text = _text(MEETING_PREP)
    assert "## 📅 Meetings" in text and "Today's Meetings" not in text
    assert "| Time | Meeting | Prep | Status |" in text
    assert "`upcoming`, `done`, `declined` or `cancelled`" in text
    assert "_Calendar not read this run._" in text
    assert "\\|prep]]" in text

def test_run_notes_name_the_slot_key() -> None:
    assert "(<slot key>)" in _text(ACTION_ITEMS) and "([mode])" not in _text(ACTION_ITEMS)
```

- [ ] **Step 3: App tests.**

```swift
@Test func readsTheOlderShapes() throws
// headers ["Time (CEST)", "Meeting", "Your RSVP", "Status"] -> 1 row, time "09:30", prepNote nil, state .done
// for cell "✅"; headers ["Time", "Meeting", "Status"] -> 1 row; headers ["Time", "Meeting"] -> rows, state .none
@Test(arguments: [("done", MeetingStatus.done), ("✅", .done), ("past", .done), ("Upcoming", .upcoming),
                  ("needsAction", .upcoming), ("❌", .declined), ("declined", .declined),
                  ("canceled", .cancelled), ("", .none), ("\u{2014}", .none), ("moved to Fri", .other("moved to Fri"))])
func statusIsReadLeniently(_ cell: String, _ state: MeetingStatus)
@Test func aTableWithoutAMeetingColumnIsNotMeetings()   // ["Time", "Topic"] -> nil
// keep: parsesTheContractTable, headersMatchWhateverTheirCase, shortRowIsSkippedNotCrashed
// BriefingRail: isPast reads state.isOver (declined and cancelled dim too); the status text shows state.word
```

- [ ] **Step 4: Run, see them fail. Implement.** `MeetingRow` keeps `status` as a `String` so nothing in
  `Meetings/` changes.
- [ ] **Step 5: Run** `.venv/bin/python -m pytest tests/unit/test_phase_content_shape.py
  tests/unit/test_phase_assembly.py` and the app command with `MeetingRowTests`, `BriefingLayoutTests`,
  `BriefingStackPagesTests`. Pass.
- [ ] **Step 6: Commit (one commit, both subtrees).** `feat: one Meetings table shape and status list, read
  leniently`. Body: no eval seed, because no eval scenario fixes a calendar to score a meetings table against.

### Task 6: A space on every action item

Model tier: design judgment.

**Files:**
- Modify: `plugin/phases/core/action-items.md` (context note frontmatter)
- Modify: `plugin/engine/tests/eval/harness/checks/daily.py` (`NOTE_KEYS`)
- Modify: `plugin/engine/tests/unit/test_eval_checks_more.py`, `test_phase_content_shape.py`
- Create: `apps/macos/Scout/ActionItems/Models/ActionItemSpaces.swift`
- Modify: `apps/macos/Scout/ActionItems/NoteFrontmatter.swift` (`space`)
- Modify: `apps/macos/Scout/ActionItems/Models/BriefingRowFacts.swift` (`spaces`, `spaceOptions`)
- Modify: `apps/macos/Scout/ActionItems/Views/FilterChipsView.swift` (`ActionItemsFilter.space`, the segment)
- Modify: `apps/macos/Scout/ActionItems/BriefingHeaderModel.swift` (`activeFilters` names the space)
- Modify: `apps/macos/Scout/ActionItems/ActionItemsView.swift`, `Views/ActionItemRow.swift`,
  `Views/ActionItemPage.swift`
- Test: `apps/macos/ScoutTests/ActionItems/ActionItemSpacesTests.swift`, `NoteFrontmatterTests.swift`,
  `ActionItemPageTests.swift`, `ActionItemRowTests.swift`, `BriefingHeaderModelTests.swift`

**Interfaces:**
- Consumes: `TaskContextNote.url(for:scoutDirectory:)`, `TaskContextNote.splitFrontmatter`,
  `VaultLayout.defaultSpace`, `SpaceChip` and `MeetingsCatalog.spaceLabel` (in `Meetings/`, called, not changed).
- Produces:

```swift
// NoteFrontmatter
/// `space:` lowercased when it has a space key's shape (`^[a-z][a-z0-9-]*$`); nil otherwise.
let space: String?

nonisolated enum ActionItemSpaces {
    /// The space of one action item: its note's `space:`, else "personal" for a section of kind `.personal`,
    /// else `VaultLayout.defaultSpace`.
    static func resolve(noteSpace: String?, kind: ActionSection.Kind) -> String
    /// Tag -> space for every tagged action item in `sections` (live and collapsed), reading only each context
    /// note's frontmatter: the file is read up to its closing fence, at most 4 KB. Blocking: off the main actor.
    static func load(_ sections: [ActionSection], scoutDirectory: URL) -> [String: String]
    /// The default space first, then the others by key.
    static func ordered(_ spaces: Set<String>) -> [String]
}

// BriefingRowFacts gains
var spaces: [String: String] = [:]   // tag -> space key
var spaceOptions: [String] = []      // ordered; the chip and the filter show only when count >= 2

// ActionItemsFilter gains
var space: String?   // nil = all spaces; `default` keeps nil
/// As before, and with `space` set, only action items whose space (by tag in `spaces`, else by section kind)
/// is that space.
func applied(to section: ActionSection, spaces: [String: String] = [:]) -> ActionSection
```

- [ ] **Step 1: Phase text and eval seed.** In `action-items.md` ("Context lives in the item's own note") the
  frontmatter list becomes `tag`, `title` (plain text), `space`, `created`, `updated`, with: "`space` is the key
  of the space the action item belongs to, from the vault's `spaces:` (the default space unless it is personal
  or plainly another registered space's). Write it when you create the note; when you update a note that has
  none, add it; change it only when the action item moves to another space." `NOTE_KEYS` gains `"space"`; the
  test's `NOTE` fixture gains `space: work`, and a new case pins that a new note without `space` fails
  (`"<TAG>: note missing frontmatter space"`). In `test_phase_content_shape.py`:
  `test_context_note_frontmatter_names_the_space` asserts "`tag`, `title` (plain text), `space`, `created`,
  `updated`" is in the text.
- [ ] **Step 2: App tests.**

```swift
// NoteFrontmatterTests
@Test func readsTheSpace()               // "space: svj" -> "svj"; "space: \"Personal\"" -> "personal";
                                          // "space: two words" -> nil; none -> nil
// ActionItemSpacesTests (temp folder with action-items/context/)
@Test func theNoteDecides()              // XI7391.md "space: svj" in a .todo section -> "svj"
@Test func thePersonalSectionIsTheFallback()   // no note, .personal -> "personal"
@Test func theDefaultSpaceIsTheLast()    // no note, .urgent -> "work"
@Test func readsOnlyTheFrontmatter()     // a note of 2 MB whose body has "space: personal" after the fence
                                          // -> the frontmatter's value; a note with no closing fence in 4 KB -> nil
                                          // (Review Focus 4)
@Test func ordered()                     // ["svj", "personal", "work"] -> ["work", "personal", "svj"]
// FilterChipsView / ActionItemsFilter
@Test func theSpaceFilterKeepsOneSpace() // space "svj": a .todo section keeps only svj-tagged rows
// BriefingHeaderModelTests
@Test func activeFiltersNameTheSpace()   // space "svj" -> names contain "Svj"
// ActionItemRowTests / ActionItemPageTests
@Test func aRowShowsItsSpaceWhenTheDayHasTwo()   // spaceOptions ["work", "svj"] -> "Space Svj" in the row
@Test func aRowHidesTheSpaceWhenTheDayHasOne()   // spaceOptions ["work"] -> no space text
@Test func thePageShowsTheSpace()        // header chip and a "Space" fact after "Priority"
```

- [ ] **Step 3: Run, see them fail. Implement.** `ActionItemsView` loads `spaces` in a `.task(id:)` keyed by the
  document's source URL and byte count, in `Task.detached`, and fills `spaceOptions`; on every day, not only
  today. The space segment (`EditorialSegmentedControl`, "All spaces" then each `MeetingsCatalog.spaceLabel`)
  sits first in the filter row, before the status segment, as the prototype's `#spaces` does, and shows only
  with two spaces or more; a filter on a space that the newly loaded day lacks resets to all. The row draws
  `SpaceChip(space:)` first in `meta`, before the tag, as `spChip` leads the prototype's `.meta`. The item page
  draws `SpaceChip` in its header meta and a "Space" fact, from `note.frontmatter.space` with the same fallback.
- [ ] **Step 4: Run** `.venv/bin/python -m pytest tests/unit/test_eval_checks_more.py
  tests/unit/test_phase_content_shape.py tests/eval` (tier-0 only; no model starts) and the app command with
  `ActionItemSpacesTests`, `NoteFrontmatterTests`, `ActionItemPageTests`, `ActionItemRowTests`,
  `BriefingHeaderModelTests`, `TaskContextNoteTests`, `BriefingLayoutTests`. Pass.
- [ ] **Step 5: Commit (one commit, both subtrees).** `feat: a space in the context note, shown and filtered on
  the Daily Briefing`

### Task 7: Space migration, the proposed list

Model tier: integration. Read only.

**Files (gitignored, never committed in this repo):**
- Create: `.superpowers/sdd/2026-12-11-daily-briefing-slice-4/space_proposal.py`
- Create: `.superpowers/sdd/2026-12-11-daily-briefing-slice-4/space-proposal.tsv`

**Interfaces:**
- Produces: a TSV with header `note_path	proposed_space	source	evidence`, one row per tag that is open
  (`- [ ] [#TAG]`) in any daily file of the 14 days ending at the vault worktree's newest daily file
  (`action-items/` and `action-items/archive/`). `source` is `lane`, `section`, `link`, `default` or
  `has-space` (already set: no change) or `no-note`; `evidence` is the one line the proposal rests on,
  cut to 200 characters.

- [ ] **Step 1: Check where you are.** `git -C /Users/esner/Scout/.claude/worktrees/app-redesign-review-4b0e44
  branch --show-current` prints `claude/app-redesign-review-4b0e44`, and `git -C ... status --short` is empty.
  Otherwise stop and report.
- [ ] **Step 2: Write `space_proposal.py`** (stdlib only, `python3 -I`, vault root as an argument, writes nothing
  in the vault). Valid keys come from the vault's `scout-config.yaml` `spaces:`. Per note, first match wins:
  1. a `**Lane:**` line: `svj` if it names the association (`svj`, case-insensitive), else `personal` if it says
     personal, else `work` if it says work;
  2. the tag's section in the newest daily file that has it: `## 👤 Personal` gives `personal`;
  3. the note's first wikilink that resolves to `knowledge-base/<key>/...` (flag it, the map found this
     unreliable);
  4. the default space.
- [ ] **Step 3: Run it** and write the TSV. Print the count per `source` and per `proposed_space`.
- [ ] **Step 4: Stop.** Hand the TSV path to the owner: they edit `proposed_space` where it is wrong, or blank it
  to skip a note, and say "confirmed". Do not start Task 8 before that.

### Task 8: Space migration, apply the confirmed list

Model tier: mechanical.

**Files:**
- Create: `.superpowers/sdd/2026-12-11-daily-briefing-slice-4/space_apply.py`
- Modify (vault worktree only): the confirmed `action-items/context/<TAG>.md` notes

- [ ] **Step 1: Re-check** the branch and a clean status as in Task 7 Step 1.
- [ ] **Step 2: Write `space_apply.py <tsv> <vault worktree>`.** For each row with a non-blank space and source
  not `has-space` or `no-note`: refuse a key not in `spaces:`; skip a note that already has `space:`; refuse a
  note without frontmatter (report it); else insert `space: <key>` as the last frontmatter line, before the
  closing `---`, keeping the file's line ending and BOM, every other byte unchanged, `updated:` untouched
  (Decision 20). `--dry-run` prints what it would change and changes nothing.
- [ ] **Step 3: Dry run**, then run. Verify: `git -C <vault wt> diff --numstat` lists exactly the applied notes,
  each `1	0`; `grep -L '^space:'` over them prints nothing.
- [ ] **Step 4: Commit in the vault worktree** with plain `git -C <vault wt> add <those paths>` and
  `git -C <vault wt> commit -m "app-redesign-review: space in <N> context notes"`. If a hook refuses, stop and
  report. Never push. Nothing changes in this repo.

### Task 9: Changelog, full run, compare with the prototype

Model tier: mechanical.

**Files:**
- Create: `plugin/changelog.d/daily-briefing-slice-4.fixed.md`, `plugin/changelog.d/daily-briefing-slice-4.changed.md`
- Create: `apps/macos/changelog.d/daily-briefing-slice-4.added.md`, `apps/macos/changelog.d/daily-briefing-slice-4.fixed.md`

- [ ] **Step 1: Write the fragments** (bullets only, no headings, no em-dashes):

```markdown
<!-- plugin/changelog.d/daily-briefing-slice-4.fixed.md -->
- `scoutctl action-items render` reads a table cell's `\|` as a pipe and keeps `[[note|alias]]` in one cell, so a Meetings row's Prep link renders as one link.
<!-- plugin/changelog.d/daily-briefing-slice-4.changed.md -->
- The Meetings table has one shape: `## 📅 Meetings`, the header `| Time | Meeting | Prep | Status |`, Status one of `upcoming`, `done`, `declined` or `cancelled`, and one line instead of the table when the calendar cannot be read.
- A context note's frontmatter names the action item's `space`.
- A Run notes entry names its slot key.
<!-- apps/macos/changelog.d/daily-briefing-slice-4.added.md -->
- The Daily Briefing header says which run last updated the day and when.
- Rows say "New today" or "Changed today" against the previous daily file.
- Rows and the action item page show a due label from the action item's `due <date>`.
- Rows and the action item page show the action item's space, and a space filter narrows the page to one space when the day has more than one.
<!-- apps/macos/changelog.d/daily-briefing-slice-4.fixed.md -->
- A Prep link written with an escaped pipe opens its meeting, and older Meetings tables (a time zone in the Time header, an RSVP column, no Prep column, status marks such as a check mark) are read.
```

- [ ] **Step 2: Check the fragments** with the dogfood checkout's engine against this worktree:
  `~/Projects/scout-next/plugin/engine/.venv/bin/python -m scout.scripts.changelog check`, run from this
  worktree's `plugin/engine` (if the module resolves to the dogfood checkout's files instead of this worktree's
  fragments, pass the worktree path the way its `--help` says). Expected: no errors.
- [ ] **Step 3: Run the full suites.** Engine: `.venv/bin/python -m pytest tests/unit tests/eval` from
  `plugin/engine`. App, as CI: `-only-testing:ScoutTests -skip-testing:ScoutTests/PageLiveUpdateTests`, then
  `-only-testing:ScoutTests/PageLiveUpdateTests`, with derived data `.../dd-slice4-full`. All pass, bar failures
  that also fail on the commit before Task 1 (list them).
- [ ] **Step 4: Compare with the prototype** in a Debug build against the vault worktree (read only: open pages,
  never type), block by block: header status line (today, an earlier day, a day whose footer has no slot key);
  a row's meta order (space chip, tag, workstream, due, badge); "New today" and "Changed today" on today only;
  the due colours; the space segment's place and its "All spaces"; the item page's Space and Due facts and
  header chip; the rail's meeting rows on a historical day with an old table. List each difference in
  `.superpowers/sdd/2026-12-11-daily-briefing-slice-4/progress.md`; fix the ones this plan covers.
- [ ] **Step 5: Commit.** `docs: changelog for the contract slice`

---

## Decisions

1. Table cells are pinned by the same six rows written into a Python and a Swift test, not by a corpus:
   `parser-corpus.json` is task-line level and has no table case. Cost if wrong: the two lists can drift;
   moving them into a `table-rows.json` contract fixture later is one file, two loaders and a `contract.yml`
   step.
2. `\|` reads as `|` in a cell value on both sides, as GFM and Obsidian read it. Cost if wrong: a cell meant to
   show a backslash before a pipe loses the backslash; no run writes that.
3. `layout_migrate._cells` stays as it is: it serves a migration that has run, and changing what it splits
   changes what it rewrites. Cost if wrong: two Python splitters remain, one of them for history only.
4. "Updated by" comes from the footer's newest entry only when its date is the file's day; its time is shown as
   written (the vault's clock), and the slot key with hyphens as spaces is the run's name. Cost if wrong: a run
   that crosses midnight falls back to the modification time; a friendlier name table is one dictionary.
5. Badges show on today only, as the prototype hides them on earlier days. Cost if wrong: one condition.
6. "Changed" means the section kind moved, the action item was done in the previous file, or its subject and
   body differ once dates and ages are folded (the engine's `stale._fold_dates`). Board fields, comments,
   details, plan markers and the context note do not count. Cost if wrong: an action item whose only news is a
   new comment shows no badge; adding comments is one comparison.
7. "New" means the tag is nowhere in the previous file, live or collapsed. The backlog is not read (it has no
   layout key and holds no open tasks today). Cost if wrong: an action item moved back from the backlog reads
   "New today".
8. The previous file is the newest earlier daily file in `action-items/` or `archive/`, not strictly the day
   before. Cost if wrong: after a gap, "Changed today" covers the whole gap.
9. The due rule is ported as the engine has it: no weekday before an ISO date. The engine's tier-ceiling and
   demotion checks use the same rule, so widening it changes run behaviour too. Cost if wrong: about one row a
   week shows no due label; widening is one regex alternative on each side and a corpus entry flipped.
10. Every corpus entry is asserted for `due`, an absent key meaning null, read on 2026-06-04 (the date the
    Python contract test already writes into its file name). Cost if wrong: none for the iOS copy (Swift's
    decoder ignores the key until its test reads it).
11. A late or today due label is `DS.Status.warn`, a later one `DS.Ink.p3`; the prototype's red is the urgent
    red, which `ColorMeaningGuardTests` keeps for urgency. Cost if wrong: a colour token, or a guard exception
    the owner grants.
12. A due label is relative to the displayed day, not the clock. Cost if wrong: an earlier day reads "2 days
    late" as of that day, which is what that day's reader saw.
13. Meeting status is a closed list of four; older values map by keyword; an unknown value shows as written; a
    blank cell shows nothing, and no status is derived from the time. Cost if wrong: today's rows with a blank
    status lack "done" until a run writes it; deriving it is one function.
14. The phase's section is `## 📅 Meetings`, the name `action-items.md` already gives it; the app finds the
    section by its emoji, so both names read. Cost if wrong: none for the app.
15. The calendar-unread case is one fixed line, `_Calendar not read this run._`, and no table. Cost if wrong:
    words; the app shows the line as prose either way.
16. The space lives in the context note's frontmatter, not on the daily file's line: an unknown `- Space:`
    sub-bullet reads as a comment by "Space" in the shipped app, scout-iOS and the engine, and would be carried
    every day. Cost if wrong: about one frontmatter read per action item per day load, off the main actor.
17. Read order: the note's `space:`, then the Personal section, then the default space. Cost if wrong: an
    unmigrated association item reads `personal` until its note gets a space.
18. The engine's own note writers (`fit` backfill, `retitle`, the restore) write no space; the phase tells runs
    to add one when they next update the note. Cost if wrong: those notes fall back to the section rule until
    touched.
19. The space is labelled by its capitalised key (`SpaceChip`), and chip and filter show only when the day has
    two spaces or more. Cost if wrong: "Svj" until display names land.
20. The migration adds one line per confirmed note and leaves `updated:` alone, since the note's context did not
    change. Cost if wrong: Obsidian's sort by `updated` misses the edit; the commit records it.
21. The Run notes template says `(<slot key>)`, matching `CONTEXT.md` and every recent file. Cost if wrong: one
    word in a phase.
22. The new row chips (space, due, badges) have no View menu toggle. Cost if wrong: one field in
    `ActionItemsDisplay.Fields` each.

## Open questions for the owner

1. The space list from Task 7: confirm or correct it (by design, Task 8 waits for this).
2. `parser-corpus.json` has a third copy in `Raven-Scout/scout-iOS-app` with no guard. Should its copy be
   updated in a PR there alongside this change, and by whom (agents here do not push)?
