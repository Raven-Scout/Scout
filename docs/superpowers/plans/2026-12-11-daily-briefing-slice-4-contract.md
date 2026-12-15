# Daily Briefing, Slice 4: Contract Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Open any vault Markdown note read only, finish the app's briefing metadata, and define the
context note's Key facts, Timeline, summary and space contract without rewriting existing vault notes.

**Architecture:** App-only work comes first: safe disk-backed note pages, the run stamp and day badges.
Cross-language tasks then fix table splitting, due dates, Meetings, the context-note contract and space.
The context-note contract has one generated fixture shared byte-for-byte by Python and Swift. The app reads
legacy timelines leniently and renders structured facts and history without changing the source Markdown.
All disk reads happen off the main actor. Existing vault notes are converted only by a later owner-requested
agent pass using the conversion spec below, never by a migration script in this slice.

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
   lines move out of the daily file), `retitle.py` `_new_note` and `context_notes.render_note`. They currently accept no space parameter; Task 8 adds optional space input and caller plumbing (Decision 18).
7. `_NON_COMMENT_AUTHORS` lives in `scout/action_items/_common.py`.
8. The guard suites are eleven now, not eight: `BannerStyleGuardTests`, `RawMarkupGuardTests` and
   `TypeRoleGuardTests` were added after slice 3's list.
9. `**Lane:**` appears in 32 notes in all (23 of the recently touched ones); 5 of them read
   `personal (SVJ ...)`, so "personal" in a Lane line does not mean the `personal` space.

## What this slice leaves alone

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
- **Prototype item data and styling.** Reuse `.facts`, `.tl`, `.te.latest` and `details.carried` from
  the single `design/app-redesign/prototype/index.html`; no prototype edit is part of this slice.
- **Meeting tables in history.** The daily files of the last 14 days have none; older tables keep their shapes
  and the app reads them leniently.
- **The scout-iOS-app copy of `parser-corpus.json`.** It lives in another repository; see the open question at
  the end.
- Any edit under `apps/macos/Scout/Meetings/` or `apps/macos/Scout/KnowledgeBase/` (another agent works there
  now). Code there may be called, not changed.

## Global Constraints

- **This amendment is documentation only:** edit only this plan, read Swift files without writing them,
  do not build, run tests or commit. Checkbox test and commit commands below are instructions for a later
  implementation session, not authorization to execute them during this amendment.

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
- **A change touching `plugin/` and `apps/` lands as ONE commit** (Tasks 4, 5, 6, 7, 8).
- **Fixtures and test strings are anonymized** with the shared stand-ins: Alex, Priya, Sam, `PROJ-1234`,
  `example-org/<repo>`, series slugs `platform-standup`, `priya-1-1`, `board-call`, spaces `work`, `personal`,
  `svj` (a space key, not a name). Reuse the documented synthetic tags IOTA, XI7391, NTX and 7391K. Do not invent a new tag or read the vault for this amendment. Future new tags require the anonymization verification in `apps/macos/CLAUDE.md` in an authorized session.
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
- **Never** run `scoutctl bootstrap upgrade`, `/scout-update`, or load a launchd job. Never read or
  write anything under `/Users/esner/Scout`, including its worktrees. Nothing in this slice rewrites existing
  vault notes. Use temporary synthetic vaults for verification and visual comparison.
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
   Swift readers or in `render.py`. Pinned in Task 4 (`anEscapedPrepLinkResolves`,
   `test_render_escaped_prep_link`, the shared rows on both sides).
2. **The corpus recipe, exactly.** Canonical file edited, both checksums set, byte copy made, one commit, and
   every corpus entry asserted for `due` on both sides (absent means null). Pinned in Task 5
   (`dueMatchesContract`, `test_due`, both checksum tests).
3. **Old files still read.** A footer without a slot key, a meetings table with `Time (CEST)`, an RSVP column or
   no Prep column, status values `✅`, `past`, `❌`, `needsAction`, a note without `space:`, a body with a prose
   deadline: each reads as before or better, never as a crash or a shifted column. Pinned in Tasks 2, 4, 5, 6, 7, 8.
4. **Cost on load.** At most one extra file parse per today load (the previous day's file), and at most one
   frontmatter read per tagged action item, both off the main actor, keyed so a reparse of unchanged bytes does
   not repeat them. Pinned in Task 3 (`aChangeOnlyComparesTodaysFile`) and Task 8 (`readsOnlyTheFrontmatter`).
5. **Vault safety and note access.** Task 1 tests existing unindexed notes, missing files, unreadable files,
   absolute paths, traversal and escaping symlinks. No index miss may become a not-found result for an existing
   file. No conversion or migration script is part of this slice.
6. **Colour meaning.** A late or today due label uses `DS.Status.warn`, never the urgent red. Pinned by
   `ColorMeaningGuardTests` in Task 5.

7. **Legacy context and lede.** Task 7 pins masked times, dated headings, undated prose, stable newest-first
   ordering, Key facts absence and trailing-arrow extraction. Pin the three-column `.facts` grid between
   lede and timeline, inline when/run labels, the newest amber marker and the separate collapsed Carried
   detail block. All timeline entries remain visible. The engine's step-down marker remains non-evidence.
8. **Absent space stays absent on screen.** Task 8 pins no chip for a note without `space:` and no inferred
   classification from a Personal section or a default space.

---

### Task 1: Open any Markdown note inside the vault

Model tier: integration.

**Files:**
- Modify: `apps/macos/Scout/ActionItems/Views/BriefingNotePage.swift` (`outcome`, `readKey`, `noteText`, `fallback`, `facts`)
- Modify: `apps/macos/Scout/ActionItems/Views/ActionItemPage.swift` (`contextNoteBox`, main-column link handler)
- Create: `apps/macos/Scout/ActionItems/Models/BriefingNoteFile.swift`
- Test: `apps/macos/ScoutTests/ActionItems/BriefingNotePageTests.swift`, `ActionItemPageTests.swift`
- Test: `apps/macos/ScoutTests/ActionItems/BriefingNoteFileTests.swift`

**Interfaces:**
- Consumes: `BriefingLinkRoute.route(for:in:onPageOf:resolveMeeting:)` in `ActionItemKey.swift`,
  `TaskContextNote.url(for:scoutDirectory:)`, `KnowledgeBaseService.resolveWikilink(_:)`,
  `KBReaderWebView` with `editable: false`. Existing routing to another action item's page stays intact.
- Produces:

```swift
nonisolated enum BriefingNoteFile {
    struct File: Equatable, Sendable {
        let path: String
        let text: String
        let modified: Date
    }
    enum Outcome: Equatable, Sendable {
        case found(File), missing, refused, unreadable
    }
    static func read(target: String, scoutDirectory: URL) -> Outcome
}
```

- [ ] **Step 1: Write tests.** `contextNoteOpensFromHeader` activates the Context note header path link and
  asserts the unindexed `action-items/context/XI7391.md` text and Open in Obsidian action appear.
  `contextNoteOpensFromWikilink` follows that own-context wikilink from the action item page and asserts the
  same read-only note page, rather than scrolling the inline box. `missingNoteSaysNotFound` asserts
  `This note was not found.` only for a nonexistent file. `existingUnreadableNoteIsNotMissing` asserts a
  separate `This note could not be read.` state. `escapingPathsAreRefused` covers `../outside.md`, absolute
  paths and an in-vault symlink to an outside file, with no text or external open action.
  `unindexedNoteUsesModificationDate` pins Updated from disk and no fabricated Kind; `indexedNoteUsesIndexFacts`
  pins index kind and updated when available; `unindexedNoteDoesNotWaitForIndex` pins index-independent load.
- [ ] **Step 2: Run the app command with `BriefingNoteFileTests`, `BriefingNotePageTests`, `ActionItemPageTests`;
  confirm the new assertions fail before implementation. This is a future implementation step, not part of this amendment.
- [ ] **Step 3: Implement.** Strip wikilink alias and heading, accept an optional `.md` suffix, reject absolute
  paths and any `..` path component before lookup. Resolve the vault root and candidate symlinks, then check
  containment by path components, not string prefix. Require a regular Markdown file. Read off the main actor
  in the page's keyed task, never gated on KB index readiness. Index resolution may supply an indexed path,
  but it must pass the same safety check. Use index facts when present; otherwise Updated is the file mtime
  and Kind is omitted. Keep refusal and read errors separate from missing. Render with `editable: false` and
  offer Open in Obsidian for safe existing notes. Only offer Open in Knowledge Base for indexed files.
  Make the header path an actual link through `openNote`; remove the own-context scroll interception for
  wikilinks on this page. No changes inside `KnowledgeBase/` or `Meetings/`.
- [ ] **Step 4: Run** the suites from Step 2 and the guard suites; expect pass.
- [ ] **Step 5: Commit.** `fix(app): open unindexed vault Markdown notes read only`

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

### Task 4: Escaped pipes in table cells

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
  Obsidian does." (Task 6 rewrites the rest of Step 4; keep this sentence there.)
- [ ] **Step 5: Run** `.venv/bin/python -m pytest tests/unit/test_action_items_render.py
  tests/unit/test_action_items_render_sections.py tests/unit/test_parser_contract.py` and the app command with
  `MeetingRowTests`, `ActionItemsParserTests`, `MeetingsCatalogTests`, `MarkdownBodyBlockTests`. Pass.
- [ ] **Step 6: Commit (one commit, both subtrees).**
  `fix: a table cell's escaped pipe is a pipe, so an escaped Prep link resolves`

### Task 5: Due label from `due <date>`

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

### Task 6: Meeting status, one table shape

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
  `_Calendar not read this run._`, and no table. Keep Task 4's sentence on `\|`. The meeting-synthesis step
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

### Task 7: Context Key facts, Timeline and summary lede

Model tier: design judgment.

**Files:**
- Modify: `plugin/phases/core/action-items.md` (context paragraph, daily summary template, `step_down` line)
- Modify only if compatibility tests require it: `plugin/engine/scout/action_items/past_due.py` (`note_entries`, `_LEADING_DATE`, `_LINE_PREFIX`)
- Create: `plugin/engine/tests/unit/test_context_note_contract.py`
- Create generated: `plugin/engine/tests/fixtures/contract/context-note.json`
- Copy generated: `apps/macos/ScoutTests/Fixtures/context-note.json`
- Modify: `.github/workflows/contract.yml`
- Test: `plugin/engine/tests/unit/test_action_items_past_due.py`, `test_phase_content_shape.py`
- Modify: `plugin/engine/tests/eval/harness/checks/daily.py`, `plugin/engine/tests/unit/test_eval_checks_more.py`
- Create: `apps/macos/Scout/ActionItems/Models/ContextNoteContent.swift`, `ActionItemSummary.swift`
- Modify: `apps/macos/Scout/ActionItems/Views/ActionItemPage.swift` (`mainColumn`, `contextNoteBox`, note load)
- Modify if extraction needs explicit entries: `apps/macos/Scout/ActionItems/LinkedNotes.swift` (`collect`)
- Create tests: `apps/macos/ScoutTests/ActionItems/ContextNoteContentTests.swift`, `ContextNoteContractTests.swift`, `ActionItemSummaryTests.swift`
- Test: `apps/macos/ScoutTests/ActionItems/ActionItemPageTests.swift`, `LinkedNotesTests.swift`

**Interfaces:**
- Consumes: `TaskContextNote.Note.body`, `TaskContextNote.read(tag:scoutDirectory:timeZone:)`,
  `MarkdownBodyBlock.blocks(from:)`, `LinkedNotes.collect(task:contextNote:)`, `ActionTask.body` (the summary).
- Produces:

```swift
nonisolated struct ContextNoteContent: Equatable, Sendable {
    struct KeyFact: Equatable, Sendable { let label: String; let value: String }
    struct Entry: Equatable, Sendable {
        let date: Date
        let time: String?
        let run: String?
        let text: String
        let sourceOrder: Int
    }
    let keyFacts: [KeyFact]
    let timeline: [Entry]
    let prose: String
    let carried: [String] // Explicit older detail moved from the daily file, separate from timeline/prose.
    static func parse(_ body: String, near: Date, calendar: Calendar) -> ContextNoteContent
}
nonisolated struct ActionItemSummary: Equatable, Sendable {
    let lede: String
    let trailingNote: String?
    static func parse(_ body: String) -> ActionItemSummary
}
```

```python
# Existing interface remains unchanged.
def note_entries(text: str, today: _dt.date) -> list[NoteEntry]: ...
# NoteEntry(on: _dt.date, text: str), is_marker and is_evidence retain their current meaning.
def test_context_note_contract() -> None: ...
```

- [ ] **Step 1: Pin the write contract in phase text and tests.** Replace the free-shape body instruction
  near "Context lives in the item's own note" with these exact section shapes:

```markdown
## Key facts
- **Label:** value

## Timeline
- YYYY-MM-DD[ HH:MM] (<run>): text
```

  Key facts has 2 to 6 label/value bullets, one per line, plain values with links allowed.
  Each `## Key facts` line maps directly to one prototype `facts: [[label, value], ...]` pair.
  Each Timeline entry's date plus literal optional time supplies `when`; `(<run>)` supplies `kind`;
  the first entry after stable newest-first ordering is `latest` (only one, including tied dates).
  Its Markdown text supplies the paragraph array `p`, preserving paragraph boundaries for legacy entries.
  Optional `## Carried detail` contains one bullet per older passage explicitly moved from the daily file;
  these passages become `carried`, never ordinary timeline entries hidden by age or an entry limit.
  Preserve their dates, run labels, links and marker phrases inside the passage. Unclassified undated
  background stays `prose`, never silently relabelled as carried detail. New writers omit the section when empty. Timeline is newest
  first, one entry per line; real optional `HH:MM`, no masked time in new output. Runs write only `briefing`,
  `consolidation`, `dreaming`, `research`; a comment recorded from the app uses the configured user's name
  (`Alex` in fixtures). The app accepts older run names without rejecting them. No new app comment-write path
  is added: existing comments still save under the daily action item, and a run copying one into the context
  note uses that author name. Update the `step_down` example to
  `- YYYY-MM-DD (consolidation): stepped down, past due with no news`, using the actual writing run when known.
  Preserve the literal marker phrase and evidence semantics. The summary is one or two plain sentences with
  no account numbers or identifiers that belong in Key facts, and no trailing arrow link. Remove the optional
  arrow-link slot and its permission from both the daily-line template and the context paragraph.
  `test_context_note_sections_and_summary` asserts headings, count, run list, plain-summary rule and updated
  marker example. Add synthetic eval cases to the existing daily check and `test_eval_checks_more.py`:
  `test_context_note_shape_accepts_canonical` passes, `test_context_note_shape_rejects_bad_run_or_fact_count`
  fails for 1 or 7 facts or a new unsupported run. Validate newly authored output, never reject legacy input
  just because it has not been converted. Seed the checks with these synthetic notes, no live-vault samples.
- [ ] **Step 2: Write parser tests with the following cases.** `legacyTimelineLines` asserts every column below.
  Dates are in December 2026, `near` is 2026-12-11, calendar Gregorian UTC. `null` means nil. Heading context
  applies only to its row. English month dates use the nearest year as the engine does. Bold date wrappers
  are accepted. Nested bullets outside a dated heading and fenced code are prose. A date prefix on a top-level
  bullet is an entry; under a dated heading, an undated line inherits that date. Strip only the entry prefix,
  retaining Markdown in text. A non-date heading ends inherited-date scope.

| Input line | Heading context | Date | Time as shown | Run | Text |
| --- | --- | --- | --- | --- | --- |
| `- 2026-12-11 (briefing): Priya replied.` | none | 2026-12-11 | null | briefing | Priya replied. |
| `- 2026-12-11 14:15 (research): Checked PROJ-1234.` | none | 2026-12-11 | 14:15 | research | Checked PROJ-1234. |
| `- 2026-12-10 14:15 CET (consolidation): Sam confirmed.` | none | 2026-12-10 | 14:15 CET | consolidation | Sam confirmed. |
| `- 2026-12-10 18:3x CET (dreaming): Linked [[people/priya]].` | none | 2026-12-10 | 18:3x CET | dreaming | Linked [[people/priya]]. |
| `- 2026-12-09 19:1x: Alex replied.` | none | 2026-12-09 | 19:1x | null | Alex replied. |
| `- 2026-12-09: Sam sent the draft.` | none | 2026-12-09 | null | null | Sam sent the draft. |
| `- Dec 8: Priya reviewed.` | none | 2026-12-08 | null | null | Priya reviewed. |
| `- **2026-12-08** (briefing): Found the thread.` | none | 2026-12-08 | null | briefing | Found the thread. |
| `- 2026-12-08 (Alex): Please ask Sam.` | none | 2026-12-08 | null | Alex | Please ask Sam. |
| `- 2026-12-08 (legacy-run): Kept for compatibility.` | none | 2026-12-08 | null | legacy-run | Kept for compatibility. |
| `- Sam sent a quote.` | `## 2026-12-07` | 2026-12-07 | null | null | Sam sent a quote. |
| `14:15 CET (research): Checked the quote.` | `## 2026-12-07` | 2026-12-07 | 14:15 CET | research | Checked the quote. |
| `- Waiting for Priya.` | none | null | null | null | prose: Waiting for Priya. |

  `undatedBulletsStayProse` asserts no timeline entry and retained prose; `invalidDatesStayProse` covers
  2026-02-30; `factsAreOptional` asserts no grid data without the section; `factsKeepLinks` asserts label/value
  extraction and intact wikilinks; `timelineIsStableNewestFirst` sorts by date then known numeric time,
  preserving source order for equal, absent or masked times rather than inventing minute values.
  `carriedDetailIsSeparate` asserts explicit Carried detail bullets populate `carried`, not `timeline`
  or `prose`; `newestEntryAloneIsLatest` pins stable ties and an empty timeline with no latest marker.
  `datedHeadingDoesNotDuplicateEntry` asserts a date-only heading supplies context without a blank entry.
- [ ] **Step 3: Generate ONE cross-language fixture.** `test_context_note_contract` builds synthetic canonical
  Markdown and expected Key facts plus date/time/run/text tuples, includes the legacy cases above and prose,
  and emits the single `context-note.json` only with `SCOUT_REGEN_CONTRACT=1`; normal runs compare generated
  bytes to canonical bytes. The fixture is the only new cross-language fixture for this task. The JSON has `canonical: {markdown, keyFacts, timeline, prose, carried}` and
  `legacy: [{markdown, keyFacts, timeline, prose, carried}]`; date expectations are ISO strings, nullable time/run.
  Swift `contextNoteMatchesContract` decodes that exact fixture and asserts all fields on every case.
  Extend `test_action_items_past_due.py` with `test_note_entries_reads_contract_timeline`: canonical entries
  retain their dates; real and masked times, runs and legacy headings remain readable; marker is not evidence,
  a reply is evidence, "still waiting" is not. Current `_LINE_PREFIX` and `_LEADING_DATE` already permit the
  canonical prefix; change `past_due.py` only if these assertions expose an incompatibility.
  From `plugin/engine`: `env SCOUT_REGEN_CONTRACT=1 .venv/bin/python -m pytest tests/unit/test_context_note_contract.py`;
  from root: `cp plugin/engine/tests/fixtures/contract/context-note.json apps/macos/ScoutTests/Fixtures/context-note.json`.
  Add `contract.yml` byte comparison with missing-copy and un-compared tracked-copy guards like existing
  fixtures. Never hand-edit either generated copy. Use only shared stand-ins and existing synthetic tags.
- [ ] **Step 4: Test lede and rendering, then run to see failures.** `trailingArrowLeavesTheLede` asserts
  `Ask Priya. · -> [[people/priya|Priya]]` becomes lede `Ask Priya.` and target
  `people/priya|Priya`; also accept the legacy Unicode arrow. `inlineLinkStaysInLede` retains a non-trailing
  link; `liftedNoteAppearsOnce` asserts the linked-notes block retains the target once through `collect` on
  the original task, with existing entity and own-context deduplication rules. Do not mutate `ActionTask`.
  `pageShowsSummaryAsLede` asserts the cleaned summary above context; `pageShowsKeyFactsAboveTimeline`
  asserts three equal columns of label/value cells after the lede and before the context timeline;
  `pageWithoutFactsHasNoGrid` asserts no empty container. `timelineMatchesPrototype` asserts every entry
  stays visible, with when and kind on the same line above its paragraphs beside the vertical rule,
  and only the newest marker filled amber. `carriedDetailStartsCollapsed` asserts the counted summary,
  disclosure chevron and expansion into paragraphs; `noCarriedDetailHasNoDisclosure` pins omission.
  `pageKeepsUndatedProseBelowTimeline` asserts retained background remains outside Carried detail.
- [ ] **Step 5: Implement.** Parse the note in the existing detached note-load task. Render the cleaned
  summary with design-system lede typography; keep original text for linked-note collection. Draw present
  Key facts using the prototype's `.facts` design: three equal columns in the main column, small muted
  labels (`DS.font(.caption2)`, `DS.Ink.p3`), medium-weight values (`DS.font(.label, weight: .medium)`,
  `DS.Ink.p1`), raised cells (`DS.Paper.raised`), soft border and one-point dividers (`DS.Rule.soft`),
  10-point rounded outer corners and 10 by 14-point cell padding. Keep the grid after the summary lede
  and before the Context note timeline, separate from the rail's one-column Details `.drail .facts`.
  The single prototype file defines this grid CSS and `i.facts` data; `openItem` currently renders
  `i.sum` as the lede and the rail Details grid, but does not interpolate `i.facts` or `i.lede`.
  This placement wires the existing main-column grid design into the lede-to-timeline sequence;
  it is a template wiring gap, not a new grid design (Decision 26).
  Follow `openItem`'s `.tl` and `.te`: a vertical `DS.Rule.soft` line, hollow `DS.Rule.hard` markers,
  and a filled `DS.Accent.fill` marker for `.latest`. Use `DS.font(.caption2, .mono, weight: .medium)`
  and `DS.Ink.p2` for `when`; put `kind` next to it in a compact `DS.Paper.sunk` badge using
  `DS.font(.micro, weight: .medium)` and `DS.Ink.p2`. Paragraphs sit to the right of the rule,
  below the when/kind line, in `DS.font(.body, .serif)` and `DS.Ink.p1`; retain source links.
  There is no separate date/run side column and no five-entry cutoff: render all timeline entries.
  After the timeline, inside the Context note box and before comments, render nonempty `carried`
  as the prototype's initially closed `details.carried`, with summary
  `Carried detail (N older entries moved from the daily file)`, right/down disclosure chevron and
  one paragraph per carried passage on expansion. Use `DS.Rule.soft`, `DS.Paper.base` within the
  notebox, `DS.Ink.p2` text and `DS.Ink.p3` chevron, following `.notebox details.carried`.
  Keep other undated prose below the history without folding it into carried detail. No Show earlier
  control: the prototype folds only its separate `carried` array, never the older timeline entries.
  Use DS tokens and existing controls throughout, with no raw colors or fonts.
- [ ] **Step 6: Run** `.venv/bin/python -m pytest tests/unit/test_context_note_contract.py tests/unit/test_action_items_past_due.py tests/unit/test_phase_content_shape.py tests/unit/test_eval_checks_more.py tests/eval`
  (tier-0 only), and the app command with `ContextNoteContentTests`, `ContextNoteContractTests`,
  `ActionItemSummaryTests`, `ActionItemPageTests`, `LinkedNotesTests`. Expect pass and byte-identical copies.
- [ ] **Step 7: Commit (one commit, both subtrees and workflow).** `feat: context facts and timeline contract with a summary lede`

### Task 8: A space on every action item

Model tier: design judgment.

**Files:**
- Modify: `plugin/phases/core/action-items.md` (context note frontmatter)
- Modify: `plugin/engine/scout/action_items/fit.py` (`note_with_moved`, `_prepare` caller)
- Modify: `plugin/engine/scout/action_items/retitle.py` (`_new_note`, `_apply` caller)
- Modify: `plugin/engine/scout/action_items/context_notes.py` (`render_note`, `backfill_context` caller)
- Test: `plugin/engine/tests/unit/test_action_items_fit.py`, `test_action_items_retitle.py`, `test_action_items_context_notes.py`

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
    /// Only the note's explicit valid `space:`; nil when absent. `kind` does not infer a space.
    static func resolve(noteSpace: String?, kind: ActionSection.Kind) -> String?
    /// Tag -> explicit space for tagged action items with a valid space in `sections` (live and collapsed), reading only each context
    /// note's frontmatter: the file is read up to its closing fence, at most 4 KB. Blocking: off the main actor.
    static func load(_ sections: [ActionSection], scoutDirectory: URL) -> [String: String]
    /// The default space first, then the others by key.
    static func ordered(_ spaces: Set<String>) -> [String]
}

// BriefingRowFacts gains
var spaces: [String: String] = [:]   // tag -> space key
var spaceOptions: [String] = []      // ordered; filter shows only when count >= 2; chip requires explicit note space

// ActionItemsFilter gains
var space: String?   // nil = all spaces; `default` keeps nil
/// As before, and with `space` set, only action items whose explicit space by tag in `spaces`
/// is that space; missing space does not match an active space filter.
func applied(to section: ActionSection, spaces: [String: String] = [:]) -> ActionSection
```

```python
# Add keyword-only optional input, preserving existing callers.
def note_with_moved(existing: str | None, *, tag: str, title: str, day: str,
                    moved: list[str], space: str | None = None) -> str | None: ...
def _new_note(tag: str, title: str, former: str, created: _dt.date, day: _dt.date,
              *, space: str | None = None) -> str: ...
def render_note(tag: str, title: str, day: str, block: list[str],
                *, space: str | None = None) -> str: ...
```

The three creation callers pass a registered space only when their input or configuration establishes it:
Use an explicit known source space first, then the registered Personal space for a Personal section,
otherwise the configured registered default space when available; without reliable configuration omit it.
Use the section attached to the tag in the source daily/backlog, not a Lane prose label. Thread the
value through the existing callers, not just unused helper parameters. Preserve existing non-creation behavior and never add or replace space on an existing note; do not invoke any writer against an existing vault in this slice.

- [ ] **Step 1: Phase text and eval seed.** In `action-items.md` ("Context lives in the item's own note") the
  frontmatter list becomes `tag`, `title` (plain text), `space`, `created`, `updated`, with: "`space` is the key
  of the space the action item belongs to, from the vault's `spaces:` (the default space unless it is personal
  or plainly another registered space's). Write it when you create the note; when this slice is implemented do not rewrite existing notes to add it; in later authorized authoring, change it only when the action item moves to another space." `NOTE_KEYS` must not unconditionally require `"space"` for legacy or unknown-space notes; the
  test's `NOTE` fixture gains `space: work`, and a new case pins that a newly authored note with a known registered space but no `space` fails
  (`"<TAG>: note missing frontmatter space"`). In `test_phase_content_shape.py`:
  `test_context_note_frontmatter_names_the_space` asserts "`tag`, `title` (plain text), `space`, `created`,
  `updated`" is in the text.
  In each engine writer's existing test file add `test_new_context_note_writes_known_space` and
  `test_new_context_note_omits_unknown_space`; assert `space: svj` or no space line respectively, through the
  creation caller. `test_existing_context_note_space_is_preserved` pins no change to an existing space;
  `test_existing_context_note_missing_space_is_not_patched` pins no new space on an existing note.
  Include these three files in Step 4's engine command. A new note without space fails the eval only when the
  scenario establishes a known registered space; unknown space must pass rather than encourage a guess.

- [ ] **Step 2: App tests.**

```swift
// NoteFrontmatterTests
@Test func readsTheSpace()               // "space: svj" -> "svj"; "space: \"Personal\"" -> "personal";
                                          // "space: two words" -> nil; none -> nil
// ActionItemSpacesTests (temp folder with action-items/context/)
@Test func theNoteDecides()              // XI7391.md "space: svj" in a .todo section -> "svj"
@Test func noSpaceInPersonalStaysAbsent()   // no note, .personal -> nil, no chip
@Test func noSpaceInUrgentStaysAbsent()    // no note, .urgent -> nil, no chip
@Test func readsOnlyTheFrontmatter()     // a note of 2 MB whose body has "space: personal" after the fence
                                          // -> the frontmatter's value; a note with no closing fence in 4 KB -> nil
                                          // (Review Focus 4)
@Test func ordered()                     // ["svj", "personal", "work"] -> ["work", "personal", "svj"]
// FilterChipsView / ActionItemsFilter
@Test func theSpaceFilterKeepsOneSpace() // space "svj": a .todo section keeps only svj-tagged rows
// BriefingHeaderModelTests
@Test func activeFiltersNameTheSpace()   // space "svj" -> names contain "Svj"
// ActionItemRowTests / ActionItemPageTests
@Test func aRowShowsItsExplicitSpace()   // explicit svj -> "Space Svj", even if it is the only space
@Test func aRowWithoutSpaceHasNoChip()   // no explicit space -> no chip, even with multiple spaceOptions
@Test func thePageShowsTheSpace()        // header chip and a "Space" fact after "Priority"
```

- [ ] **Step 3: Run, see them fail. Implement.** `ActionItemsView` loads `spaces` in a `.task(id:)` keyed by the
  document's source URL and byte count, in `Task.detached`, and fills `spaceOptions`; on every day, not only
  today. The space segment (`EditorialSegmentedControl`, "All spaces" then each `MeetingsCatalog.spaceLabel`)
  sits first in the filter row, before the status segment, as the prototype's `#spaces` does, and shows only
  with two spaces or more; a filter on a space that the newly loaded day lacks resets to all. The row draws
  `SpaceChip(space:)` only for an explicit space, first in `meta`, before the tag, as `spChip` leads the prototype's `.meta`. The item page
  draws `SpaceChip` in its header meta and a "Space" fact, only from `note.frontmatter.space`; no chip or Space fact when absent.
- [ ] **Step 4: Run** `.venv/bin/python -m pytest tests/unit/test_eval_checks_more.py
  tests/unit/test_phase_content_shape.py tests/unit/test_action_items_fit.py
  tests/unit/test_action_items_retitle.py tests/unit/test_action_items_context_notes.py tests/eval` (tier-0 only; no model starts) and the app command with
  `ActionItemSpacesTests`, `NoteFrontmatterTests`, `ActionItemPageTests`, `ActionItemRowTests`,
  `BriefingHeaderModelTests`, `TaskContextNoteTests`, `BriefingLayoutTests`. Pass.
- [ ] **Step 5: Commit (one commit, both subtrees).** `feat: a space in the context note, shown and filtered on
  the Daily Briefing`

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
- Context notes define Key facts and a dated Timeline; summaries are plain sentences without trailing links.
- Context-note creation records a known space without rewriting existing notes.
- A Run notes entry names its slot key.
<!-- apps/macos/changelog.d/daily-briefing-slice-4.added.md -->
- Vault Markdown notes open read only even outside the Knowledge Base index.
- Action item pages show a summary lede, Key facts and a dated timeline with all entries visible and separate carried detail initially collapsed.
- The Daily Briefing header says which run last updated the day and when.
- Rows say "New today" or "Changed today" against the previous daily file.
- Rows and the action item page show a due label from the action item's `due <date>`.
- Rows and the action item page show an explicit context-note space when present, and a space filter narrows the page to one space when the day has more than one.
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
- [ ] **Step 4: Compare with the prototype** in a Debug build against a temporary synthetic vault (read only: open pages,
  never type), block by block: header status line (today, an earlier day, a day whose footer has no slot key);
  a row's meta order (space chip, tag, workstream, due, badge); "New today" and "Changed today" on today only;
  the due colours; the space segment's place and its "All spaces"; the item page's explicit Space and Due facts and
  header chip, absent-space state, cleaned summary lede, three-column Key facts grid between lede and timeline, inline when/kind labels, newest amber marker,
  all timeline paragraphs visible and the counted Carried detail disclosure before comments (Decision 26);
  the Context note header link and a wikilink to an unindexed Markdown note; the rail's meeting rows on a historical day with an old table. List each difference in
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
17. Only an explicit context-note `space:` yields a chip or Space fact. Missing space remains unclassified
    and does not match an active space filter. No section or default fallback in the app.
18. All three engine creation writers accept optional space and their callers pass it when known. Unknown
    space is omitted, never guessed; existing notes are not bulk patched or converted.
19. Space labels remain capitalized keys. Explicit chips show even for one space; the filter needs at least
    two explicit spaces. Notes without space show no chip.
20. No migration tasks, proposal list or conversion script. A later owner-requested agent pass converts
    notes by judgment using the conversion spec below. Nothing in this slice rewrites existing vault notes.
21. The Run notes template says `(<slot key>)`, matching `CONTEXT.md` and every recent file. Cost if wrong: one
    word in a phase.
22. The new row chips (space, due, badges) have no View menu toggle. Cost if wrong: one field in
    `ActionItemsDisplay.Fields` each.

23. Safe disk resolution, not KB membership, determines whether a Markdown note opens. Missing, refused
    and unreadable are distinct states; only missing shows the not-found text (Task 1).
24. Runs write the strict Key facts and Timeline contract; the app reads legacy dates, masked times, headings
    and run names leniently. One generated cross-language fixture pins both paths (Task 7).
25. The action item's summary is the lede. Trailing arrow links leave the displayed lede but remain in Linked
    notes under existing deduplication rules; the app never rewrites the daily file for this (Task 7).
26. Reuse the prototype's existing three-column `.facts` design and fact-pair data in the main column
    between lede and timeline. `openItem` currently interpolates `i.sum`, timeline and carried, but leaves
    `i.facts` and `i.lede` unused; its rendered `.facts` is the one-column rail Details grid. Cost: wire
    the existing main-column facts design into that sequence and pin its placement in Task 7.
    Follow its inline when/kind labels and amber latest marker. There is no Show earlier equivalent:
    all timeline entries render, while only separate carried passages start collapsed under
    `Carried detail (N older entries moved from the daily file)`. Cost versus a five-entry cutoff:
    long timelines make the page taller; no arbitrary age-based hiding or extra expansion state.

## Conversion spec for the later agent pass

Only on the owner's later request, an agent reviews each existing note and its action item, with judgment:

- Frontmatter: retain tag, plain title, created and updated semantics; add the known registered `space:` key.
  Do not infer `personal` from a Lane label alone; ask or leave unresolved when evidence is ambiguous.
- Summary: the daily action item's body is one or two plain sentences describing the next step or state.
  Move account numbers and identifiers into Key facts and trailing-arrow note targets into durable note links.
  Do not invent missing facts or dates.
- Key facts: `## Key facts` with 2 to 6 `- **Label:** value` lines, plain values, links allowed. Select the
  current facts by reading the evidence; preserve source links. Flag insufficient evidence rather than pad.
- Timeline: `## Timeline` with newest-first `- YYYY-MM-DD[ HH:MM] (<run>): text` entries. Use briefing,
  consolidation, dreaming or research, or the user's name for an app comment. Preserve provenance and evidence;
  resolve legacy run names by evidence, not a mechanical substitution. Do not invent minutes for masked times.
- Retained prose: preserve relevant undated background below the structured history. Put explicitly
  identified older passages moved from the daily file in optional `## Carried detail`, one bullet per
  passage, mapped to `carried` and collapsed separately. Do not move timeline entries there merely for age.
  Preserve the exact step-down marker phrase and its date so quiet-day calculation remains valid.
- Links: context-note paths stay vault-relative and open read only; re-tags retain the existing rename rule.
  Report unresolved classifications or dates for review. This spec authorizes no conversion in this slice.

## Open questions for the owner

1. `parser-corpus.json` has a third copy in `Raven-Scout/scout-iOS-app` with no guard. Its coordinated update
   and verification need a separate authorized checkout and owner assignment. This plan changes only the
   monorepo copies and does not claim the iOS copy is verified.
2. No format or migration approval is pending. The timing and note selection for the later agent conversion
   remain the owner's choice, outside this slice.
