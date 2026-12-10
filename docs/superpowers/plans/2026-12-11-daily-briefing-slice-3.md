# Daily Briefing, Slice 3: Meetings Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A Meetings page in the sidebar lists today's meetings and every series with its dated meetings, and a
meeting opens as a page with its Prep, Notes and Synthesis: Prep and Notes are edited in place and save as you
type, Synthesis is read only. The page opens from the Meetings page, from the Daily Briefing rail's meeting rows
and from any link to a meeting file.

**Architecture:** A meeting is its dated file, `knowledge-base/<space>/meetings/<slug>/YYYY-MM-DD.md`
(`plugin/phases/core/meeting-prep.md`). The app finds meetings itself: the registry table in
`knowledge-base/meetings.md` plus a scan of each space's `meetings/` folder (`MeetingsCatalog`); no engine
command lists them. A pure `MeetingFile` splits a file into its header lines, Prep parts, Notes and Synthesis by
line ranges and makes line-exact edits, so bytes outside an edit never change. One `MeetingFileEditor` per open
page holds the text and saves it through `KnowledgeBaseFileWriter.save`, the Knowledge Base page's write path
(inside-KB and Lab guards, byte baseline conflict check, atomic replace, a scoped git commit), two seconds after
the last keystroke and at once when an editor closes or the page goes. The meeting page is one more
`BriefingRoute` (`.meeting(MeetingRef)`, which replaces slice 2's `.prep`) drawn in `BriefingPageFrame` and
`BriefingPageColumns`; the Meetings page hosts its own `BriefingStack` the way `ActionItemsView` does, with a
breadcrumb rooted at "Meetings".

**Tech Stack:** Swift 6, SwiftUI, Swift Testing (`@Test`, `#expect`), the app's design system (`DS.*` in
`apps/macos/Scout/Utilities/`), `MarkdownBodyView` for Prep and Synthesis, `KnowledgeBaseFileWriter` and
`KBDraftStore` for saving.

**Spec:** `design/app-redesign/engine-work.md` (section 1 "Shell and navigation" and "Meetings", section 2,
section 5 "Continuous save and commits" and "Prep and runs") and the prototype
`design/app-redesign/prototype/index.html` (`#meetingsPg`, `renderM`, `.series`, `.mwhen`, `openMeeting`,
`renderDoc`, `docSections`, `editSec`, `.kbdoc`, `.kbl`, `.secedit`, `.notesarea`, `.prepsec`, `.prephead`,
`.kbctl`, the `.mt` rail rows and `crumbs()`). The slice 2 plan
(`docs/superpowers/plans/2026-12-10-daily-briefing-slice-2.md`) and its ledger
(`.superpowers/sdd/2026-12-10-daily-briefing-slice-2/progress.md`) hold the page architecture this slice builds on.

## What this slice leaves alone (engine work or out of scope)

Each line names what the prototype shows and the data that is missing; the layout leaves the element out
cleanly so the page still reads as the prototype's.

- **A meeting's status outside the daily file.** "upcoming" and "done" live only in the daily action-items
  file's Meetings table (Status column). A meeting file has no status field. The Details fact "Status" and the
  header's status tag show only when the page is opened from a rail row; the Meetings page's rows show the
  prototype's other tags ("prep ready", "synthesis written", "no synthesis", "N notes"), read from the file.
- **A space's display name.** `scoutctl vault layout` gives space keys (`work`, `personal`, `svj`), not labels
  ("HOA" in the prototype). The app capitalises the key. Needs a `label` per space in the layout contract.
- **A run that regenerates Prep must leave the owner's edits alone.** The phase creates the dated file only when
  it does not exist, but nothing states that an existing Prep block is kept (engine-work.md section 5). Phase
  work. The app's side is the conflict guard: it never overwrites a file a run changed (Review Focus 1).
- **Renaming "Next Session Notes (from inbox)"** so it is not confused with the meeting's Notes. A phase change;
  the app shows the heading as written.
- **The Ask Claude bar** ("Ask Claude about this meeting"), Questions, transcripts, and the space filter on the
  Daily Briefing. Not in this slice.
- **The one-off meetings table** in the registry. A one-off meeting with a folder is listed as a series of one;
  the table itself is not read.
- **A rich editor.** Editing is raw Markdown per part, as the prototype and the board ticket "Rich WYSIWYG editor
  for notes" say.
- Any engine, plugin, phase or contract-fixture change. The contract slice that follows this one (ledger ruling,
  2026-12-10) is where status and space labels would go.

## Global Constraints

- Work in `apps/macos/` only. No engine, plugin or contract-fixture change.
- Branch `claude/daily-briefing-slice-1`, the same branch as slices 1 and 2. Start after slice 2 is complete
  (its Task 11 committed): Task 5 replaces the `.prep` route that slice 2's Task 10 wires. No push, no PR from
  this plan. Further updates on `main` are ignored (owner, 2026-12-10).
- **Line numbers are hints only. Find each place by the symbol named.**
- Never touch the vault (`~/Scout`), not even to read. Tests use temp vaults (`SmokeVault`, or a temp folder with
  `knowledge-base/`) and anonymized text: Alex, Priya, Sam, `PROJ-1234`, `example-org/<repo>`, invented tags
  (`XI7391`, `IOTA`, `NTX`, `BBBB`), series slugs `platform-standup`, `priya-1-1`, `board-call`.
- **App writes to the vault go through `KnowledgeBaseFileWriter.save` only** (`AppState.knowledgeBaseWriterBox`),
  with the baseline captured at load. No `FileManager` or `Data.write` to a meeting file anywhere in `Scout/`.
- No AI attribution in commits or files. No em-dashes in new UI text, comments, tests or the changelog. Where a
  test needs the phase's title separator, write it as `\u{2014}`.
- Build: `xcodebuild -scheme Scout -destination 'platform=macOS' build` from `apps/macos/`.
- Test one suite: `xcodebuild -scheme Scout -destination 'platform=macOS' test -only-testing:ScoutTests/<Suite>`.
- Targeted suites per task; the controller runs the full suite after Task 6, after Task 9 and at the end
  (owner, 2026-12-10). Window suites alone when the parallel run is flaky.
- Full run as CI: `-only-testing:ScoutTests -skip-testing:ScoutTests/PageLiveUpdateTests`, then
  `-only-testing:ScoutTests/PageLiveUpdateTests` (`.github/workflows/app-ci.yml`).
- New files land in the target by themselves (the project's `Scout` and `ScoutTests` folders are synchronized
  root groups). New code goes in `apps/macos/Scout/Meetings/`, new tests in `apps/macos/ScoutTests/Meetings/`.
- Design-system styles only: `DS.font`, `DS.Ink`, `DS.Paper`, `.editorialCard`, `DSPill`, `.dsChip`, `.dsTag`,
  `DSField`, the DS button styles, `.plainHit`, `EditorialSegmentedControl`. The guard suites in
  `ScoutTests/Utilities/` (`RawFontGuardTests`, `ButtonStyleGuardTests`, `CardStyleGuardTests`,
  `ChipStyleGuardTests`, `FieldStyleGuardTests`, `ColorMeaningGuardTests`, `FocusContainerGuardTests`,
  `ShortcutLabelGuardTests`) must pass. A focusable container uses `dsFocusContainer` and rings something with
  `dsCursorRing` (never `.focusable(`); a new ring goes into `FocusContainerGuardTests.cursorRings`. Keyboard
  shortcuts go in `AppShortcut`; keycap text comes from `ShortcutLabel`. Do not bind ⌘[ (the Lab's step back).
- `NavigationSplitView` stays the window root. No `LazyVStack` in a list (#83). Nothing scroll-driven writes
  observed state (#83, #88). No file read in a view's `body`: reads happen in `.task`, off the main actor.
- **One new `SidebarItem` case, `.meetings`** (Task 8). `AccessibilityFoundationTests` moves to 9 pages, ⌘1 to ⌘9.
- `CONTEXT.md` words: "action item", "context note", "tag", "daily action-items file", "digest", "space". A
  "session" is a Claude Code conversation, so the UI says "meeting" where the prototype says "session" ("3
  meetings", "Last meeting"). Code names a Prep subsection a "part" (`PrepPart`), so it is not confused with the
  daily file's sections (`ActionSection`); the one UI hint keeps the prototype's "section".
- Tests inject locale (`en_US_POSIX` or `en_US`), calendar (Gregorian) and time zone (`UTC` or `Europe/Prague`)
  wherever a date is formatted or compared.
- **The prototype is the visual target** (owner, 2026-12-10, `constraints.md`): for every view, match the
  prototype's structure, order, hierarchy, spacing rhythm, relative type sizes and emphasis with `DS.*` tokens,
  not its raw values or fonts. A visible departure the plan does not ask for is a review finding.
- Changelog fragments: `apps/macos/changelog.d/daily-briefing-slice-3.added.md` and
  `daily-briefing-slice-3.changed.md` (bullets only, format in `plugin/changelog.d/README.md`).

## Review Focus

1. **A run writes the meeting file while the owner is editing it** (a consolidation run fills Synthesis while a
   Notes edit waits for its save, or a briefing run rewrites Prep while a part is open). The owner's text must
   never overwrite the run's and the run's must never silently replace the owner's: the save is refused, the
   page says the file changed on disk and offers the Knowledge Base's three choices, and saving pauses until one
   is picked. Pinned in Task 4 (`aRunsWriteIsNotOverwritten`, `aChangeOnDiskUnderAnEditIsAConflict`) and Task 7
   (`aChangeOnDiskWhileEditingShowsTheBanner`).
2. **A meeting with no file.** A day file with no Meetings section, a row with no Prep link, a Prep link whose
   file is gone or never existed, a vault with no registry and no `meetings/` folders. The rail shows "No prep
   file" and nothing to click; the page says which file it looked for and goes Back; the Meetings page shows its
   empty line. Pinned in Task 2 (`anUnknownLinkResolvesToNil`), Task 6 (`aMeetingWithoutAFileSaysSo`), Task 9
   (`anEmptyVaultSaysSo`) and Task 10 (`aRowWithoutPrepIsNotAButton`).
3. **A meeting file outside the template**: frontmatter, a BOM, CRLF line ends, `---` or `***` rules, an extra
   `## Agenda`, no `## Prep`, no `## Notes`, a multi-line HTML comment. An edit changes only the lines it
   edits; every other byte stays. Pinned in Task 1 (`editingAPartChangesOnlyItsLines`,
   `frontmatterAndCRLFStayAsTheyWere`, `aFileWithoutNotesGetsThem`, `aFileOutsideTheTemplate`).
4. **An earlier day.** The rail of an earlier day opens that day's file, with the day in the breadcrumb, and the
   page is editable (Decision 5); the Meetings page lists earlier meetings under their series. Pinned in Task 5
   (`meetingFromTheBriefingOnAnEarlierDay`) and Task 10 (`anEarlierDaysMeetingOpensThatDaysFile`).
5. **Long notes and many files.** Notes of several hundred lines grow the text area and the page scrolls with
   the header and breadcrumb in place; typing does not reparse the whole file per keystroke; a series with
   hundreds of dated files reads only its newest ten. Pinned in Task 1 (`theRangeFollowsAGrowingEdit`), Task 2
   (`onlyTheNewestAreRead`) and Task 7 (`longNotesScrollThePage`).

---

### Task 1: The meeting file

Model tier: design judgment.

**Files:**
- Create: `apps/macos/Scout/Meetings/MeetingFile.swift`
- Test: `apps/macos/ScoutTests/Meetings/MeetingFileTests.swift`

**Interfaces:**
- Produces:

```swift
nonisolated struct MeetingFile: Equatable, Sendable {
    /// A `###` subsection of `## Prep` (or, in a file without `## Prep`, a headed part of the body before Notes
    /// and Synthesis): the prototype's "section" (`docSections`).
    struct PrepPart: Equatable, Sendable {
        /// The heading's text without its `#`s; nil for lines before the first heading.
        let heading: String?
        /// The part's body lines (0-based, end exclusive), blank lines at either end left out. A part with no text
        /// has an empty range at the line after its heading.
        let lines: Range<Int>
        /// Those lines joined with "\n", comment lines included (a part's editor shows them).
        let body: String
    }
    /// The `# ` heading without a trailing " \u{2014} YYYY-MM-DD" (or " - YYYY-MM-DD"); nil when there is none.
    let title: String?
    /// `**Time:**` and `**Attendees:**` values, trimmed; nil when absent.
    let time: String?
    let attendees: String?
    /// Whether the file has a `## Prep` heading.
    let hasPrep: Bool
    let prep: [PrepPart]
    /// The `## Notes` body without HTML comment lines (`<!--` through `-->`, one line or several), blank lines at
    /// either end left out; "" when there is no Notes heading or nothing under it.
    let notes: String
    /// Non-blank lines of `notes` (a row's "2 notes").
    let noteCount: Int
    /// The `## Synthesis` body without HTML comment lines, trimmed; "" when not written.
    let synthesis: String

    /// Frontmatter (a leading `---` block) is skipped for parsing, never removed. Lines split on "\n"; a "\r" at a
    /// line's end is ignored when matching and kept when writing. A part ends at the next `#`, `##` or `###`
    /// heading or a thematic break (`***`, `---`, `___`); `####` and deeper stay inside the part.
    init(text: String)

    /// `text` with `lines` replaced by `body`'s lines, and the range those lines now take, so an open editor
    /// can keep replacing its own lines while the part grows or shrinks (the prototype's `editSec`).
    static func replacing(lines: Range<Int>, in text: String, with body: String) -> (text: String, lines: Range<Int>)

    /// `text` with the Notes body set to `notes`. Comment lines under `## Notes` stay first, the notes follow
    /// them. With no `## Notes`, one is added before `## Synthesis` (after a blank line; preceded by a `***` line
    /// when the file separates its parts with `***`), or at the end when there is no Synthesis either.
    static func replacingNotes(in text: String, with notes: String) -> String
}
```

- [ ] **Step 1: Write `MeetingFileTests`.** The fixture is the phase template filled in (`meeting-prep.md` Step 2),
  with frontmatter `type: meeting-occurrence` / `date: 2026-12-08`, title
  `# Platform standup \u{2014} 2026-12-08`, `**Time:** 09:30`, `**Attendees:** Alex, Priya`, four Prep parts
  (the second empty), `***`, `## Notes` with the template's comment, `***`, `## Synthesis` with its comment.

```swift
@Test func readsThePhaseTemplate()
// title "Platform standup", time "09:30", attendees "Alex, Priya", hasPrep true,
// prep.map(\.heading) == ["Since Last Session (2026-12-01)", "Open Action Items from Last Session",
//   "Next Session Notes (from inbox)", "Suggested Talking Points"], notes "", noteCount 0, synthesis ""
@Test func aPartStopsAtTheRule()               // the last part's body has no "***" and no "## Notes"
@Test func anEmptyPartHasAnEmptyRangeAfterItsHeading()   // prep[1].lines.isEmpty, lowerBound == heading line + 1
@Test func notesLeaveOutTheirPlaceholder()     // Notes "<!-- Write ... -->\nTomas needs two more days." -> notes
                                               // "Tomas needs two more days.", noteCount 1
@Test func aMultiLineCommentIsLeftOut()        // "<!--\nfill me\n-->\nreal" -> notes "real"
@Test func synthesisKeepsItsTables()           // synthesis contains "| Decision | Owner | Also updated in |"
@Test func aTitleLosesItsDate()                // "# Platform standup \u{2014} 2026-12-08" -> "Platform standup";
                                               // "# 1:1 with Priya" -> "1:1 with Priya"; no heading -> nil
@Test func editingAPartChangesOnlyItsLines()   // (Review Focus 3)
// replacing(lines: prep[0].lines, with: "- One\n- Two"): the text before prep[0].lines.lowerBound and after its
// upperBound is byte-identical to the original's (compare the joined line arrays)
@Test func anEmptyPartTakesTextAfterItsHeading()
// replacing(lines: prep[1].lines, with: "- Book the room") -> the line after "### Open Action Items..." is
// "- Book the room"; MeetingFile(text:).prep[1].body == "- Book the room"
@Test func theRangeFollowsAGrowingEdit()        // (Review Focus 5)
// one line replaced by three -> returned range count 3; replacing that range with "x" -> count 1, the part's
// body "x", the next heading untouched
@Test func notesAreWrittenUnderTheirPlaceholder()
// replacingNotes(with: "Tomas needs two more days.") -> the Notes body is the comment line, then the note;
// the Synthesis part is byte-identical
@Test func aFileWithoutNotesGetsThem()          // (Review Focus 3)
// no "## Notes", has "***" rules and "## Synthesis" -> "***\n\n## Notes\n\nA note\n\n" sits before
// "## Synthesis"; no Synthesis either -> "## Notes\n\nA note\n" at the end
@Test func aFileOutsideTheTemplate()            // (Review Focus 3)
// "# Kickoff\n\n## Agenda\n- Scope\n\n## Decisions\n- Ship it" -> hasPrep false,
// prep.map(\.heading) == ["Agenda", "Decisions"], notes "", synthesis ""
@Test func frontmatterAndCRLFStayAsTheyWere()   // (Review Focus 3)
// a CRLF file with frontmatter: an edit to one part keeps "\r" on every other line and the frontmatter bytes
```

- [ ] **Step 2: Run `MeetingFileTests`, see them fail** (`MeetingFile` not defined).
- [ ] **Step 3: Implement `MeetingFile`.** One pass over the lines; no regex per keystroke (`replacing` splits and
  joins only). The BOM is the writer's business (`KnowledgeBaseFileWriter.performSave` keeps it); the text here
  is the decoded text.
- [ ] **Step 4: Run `MeetingFileTests`.** Pass.
- [ ] **Step 5: Commit.** `feat(app): a meeting file's prep, notes and synthesis, with line-exact edits`

### Task 2: Finding meetings

Model tier: integration.

**Files:**
- Create: `apps/macos/Scout/Meetings/MeetingsCatalog.swift`
- Modify: `apps/macos/Scout/Shell/VaultLayout.swift` (`spaceMeetingsDir`)
- Modify: `apps/macos/ScoutTests/Engine/VaultLayoutContractTests.swift` (one pin)
- Test: `apps/macos/ScoutTests/Meetings/MeetingsCatalogTests.swift`

**Interfaces:**
- Consumes: `MeetingFile` (Task 1), `FirstWikilink`, `BriefingBreadcrumb.noteName`, `VaultLayout.meetingsRegistry`.
- Produces:

```swift
// VaultLayout
/// A space's meetings folder; "{space}" is the space key. Pinned to `space_paths.meetings` in the layout fixture.
static let spaceMeetingsDir = "knowledge-base/{space}/meetings"

nonisolated struct MeetingsCatalog: Equatable, Sendable {
    struct Summary: Equatable, Sendable {
        let title: String?; let time: String?; let hasSynthesis: Bool; let noteCount: Int
        init(_ file: MeetingFile)
    }
    struct Meeting: Equatable, Sendable, Identifiable {
        let path: String      // "knowledge-base/work/meetings/platform-standup/2026-12-08.md"
        let space: String     // "work"
        let slug: String      // "platform-standup"
        let date: String      // "2026-12-08"
        let summary: Summary? // read for today's meetings and each series' newest `readPerSeries`; else nil
        var id: String { path }
    }
    struct Series: Equatable, Sendable, Identifiable {
        let slug: String
        let space: String
        /// The registry link's alias, else the home file's `# ` title, else the slug.
        let name: String
        /// The registry row's Calendar match cell; nil for a folder with no registry row.
        let match: String?
        let meetings: [Meeting]   // newest first; every dated file counted, only the newest read
        var id: String { space + "/" + slug }
    }
    struct RegistryRow: Equatable, Sendable { let slug: String; let name: String; let space: String; let match: String? }

    static let readPerSeries = 10
    let series: [Series]       // registry order, then folders without a row by name
    let today: [Meeting]       // files named `today`, by `**Time:**` (no time last, then by name)
    let spaces: [String]       // space keys that have a series, in first-seen order
    static let empty: MeetingsCatalog

    /// Blocking file reads: call it off the main actor. A missing knowledge base or registry gives what the
    /// folders give; nothing at all gives `empty`.
    static func load(scoutDirectory: URL, today: String) -> MeetingsCatalog
    /// "## Active Recurring Meetings" rows of `knowledge-base/meetings.md`: Meeting | Space | Calendar match.
    /// The slug is the Meeting cell's first wikilink's last path component (`noteName`), else the cell's text
    /// lowercased with runs of non-alphanumerics as "-"; the name is the link's alias, else its text.
    static func registry(_ text: String) -> [RegistryRow]
    /// A prep link ("platform-standup/2026-12-08", with or without ".md") or a vault-relative path to the dated
    /// file's vault-relative path, by the filesystem (one `fileExists` per space); nil when there is no file.
    static func resolve(_ target: String, scoutDirectory: URL) -> String?
    /// The date of the dated file before `path` in its folder ("Last meeting"); nil for the first.
    static func lastMeeting(before path: String, scoutDirectory: URL) -> String?
    /// "work" -> "Work", "personal" -> "Personal", "svj" -> "Svj".
    static func spaceLabel(_ key: String) -> String
}
```

- [ ] **Step 1: Write `MeetingsCatalogTests`** on a temp folder (`FileManager.default.temporaryDirectory`, removed
  in `deinit` of a small fixture struct). The registry has rows
  `| [[platform-standup\|Platform standup]] | work | platform standup |` and
  `| [[board-call]] | svj | board call |`; folders `knowledge-base/work/meetings/platform-standup/` with
  `platform-standup.md` (home) and `2026-12-01.md`, `2026-12-08.md`; `knowledge-base/personal/meetings/priya-1-1/`
  with `2026-12-08.md` (time 11:00) and no registry row.

```swift
@Test func namesComeFromTheRegistry()          // series[0].name "Platform standup", match "platform standup"
@Test func aFolderWithoutARegistryRowIsListed()  // "priya-1-1", space "personal", match nil, after registry rows
@Test func aRegistryRowWithoutAFolderHasNoMeetings()  // "board-call", space "svj", meetings []
@Test func theHomeFileIsNotAMeeting()          // platform-standup meetings are the two dated files only
@Test func meetingsAreNewestFirst()            // dates ["2026-12-08", "2026-12-01"]
@Test func todayIsTheFilesNamedToday()         // today "2026-12-08": paths of platform-standup (09:30) then
                                               // priya-1-1 (11:00)
@Test func onlyTheNewestAreRead()              // 12 dated files: first 10 have a summary, the last 2 nil;
                                               // meetings.count == 12   (Review Focus 5)
@Test func resolvesAPrepLink()                 // "priya-1-1/2026-12-08" -> the personal path; "...2026-12-08.md" too
@Test func anUnknownLinkResolvesToNil()        // "nobody/2026-12-08" -> nil; "platform-standup/2026-11-01" -> nil
                                               // (Review Focus 2)
@Test func aVaultWithoutMeetingsIsEmpty()      // no knowledge-base folder -> .empty
@Test func lastMeetingIsTheFileBefore()        // before ".../2026-12-08.md" -> "2026-12-01"; before 12-01 -> nil
@Test func spaceLabels()                       // "work" -> "Work", "svj" -> "Svj"
```

  In `VaultLayoutContractTests`, beside the `projects` pin:
  `#expect(spacePaths["meetings"] == VaultLayout.spaceMeetingsDir)`.

- [ ] **Step 2: Run `MeetingsCatalogTests` and `VaultLayoutContractTests`, see them fail.**
- [ ] **Step 3: Implement.** Space folders are `knowledge-base/<key>/` folders that hold a `meetings/` folder
  (from `spaceMeetingsDir`); a dated file matches `^\d{4}-\d{2}-\d{2}\.md$`. The registry is read with
  `ActionItemsParser`'s table reading if it can be reached without the daily-file context, else a small
  pipe-table reader in this file. No `KnowledgeBaseService` dependency: the catalog must work before the index
  is built.
- [ ] **Step 4: Run both suites.** Pass.
- [ ] **Step 5: Commit.** `feat(app): the app finds meetings from the registry and the meetings folders`

### Task 3: Tables in a Markdown body

Model tier: mechanical.

A written Synthesis has two tables (Decisions Made, Action Items); `MarkdownBodyView` drops them today.

**Files:**
- Modify: `apps/macos/Scout/Utilities/Markdown/MarkdownBodyBlock.swift` (`case table`)
- Modify: the view that draws `MarkdownBodyBlock` (`MarkdownBodyView`; find it by name)
- Test: `apps/macos/ScoutTests/Utilities/MarkdownBodyBlockTests.swift` (or the suite that tests `blocks(from:)`;
  find it by `MarkdownBodyBlock.blocks`), `apps/macos/ScoutTests/Shell/ComponentSmokeTests.swift`

**Interfaces:**
- Produces: `case table(headers: [String], rows: [[String]])` in `MarkdownBodyBlock`. A table is a `|` line
  followed by a delimiter line (`|---|:---:|`), then `|` lines until one that is not; cells trimmed, `\|` kept
  as a literal `|` inside a cell. A `|` line with no delimiter line after it stays prose.

- [ ] **Step 1: Write the tests.**

```swift
@Test func aPipeTableIsATable()
// "| Decision | Owner |\n|---|---|\n| Keep the current supplier | Alex |" ->
// [.table(headers: ["Decision", "Owner"], rows: [["Keep the current supplier", "Alex"]])]
@Test func aPipeLineWithoutADelimiterIsProse()   // "| not a table |" -> [.prose(...)]
@Test func anEscapedPipeStaysInItsCell()         // "| a \| b | c |" -> cells ["a | b", "c"]
@Test func aTableEndsAtTheFirstOtherLine()       // table, then "- next" -> [.table(...), .list(...)]
// ComponentSmokeTests
@Test("a Markdown body draws a table's header and cells")
// nodes contain "Decision", "Owner", "Keep the current supplier", "Alex"
```

- [ ] **Step 2: Run, see them fail.**
- [ ] **Step 3: Implement.** Draw the table as `MeetingsTableView` draws a table (header in the label style,
  cells as `InlineMarkdownText`, hairline `EditorialRule` between rows), horizontally scrollable when wider than
  the column. Context notes get tables too (they were dropped before).
- [ ] **Step 4: Run the two suites, `TaskContextNoteTests`, `RawFontGuardTests`.** Pass.
- [ ] **Step 5: Commit.** `feat(app): a Markdown body draws its tables`

### Task 4: Saving as you type

Model tier: design judgment.

**Files:**
- Create: `apps/macos/Scout/Meetings/MeetingFileEditor.swift`
- Test: `apps/macos/ScoutTests/Meetings/MeetingFileEditorTests.swift`

**Interfaces:**
- Consumes: `MeetingFile` (Task 1); `KnowledgeBaseFileWriter.save(fileURL:contents:baselineContents:label:)`,
  `KBWriterError`, `KBDraftStore`, `KBDraft`, `KBEditorView.externalChange(...)`,
  `KBEditorView.ConflictChoice`, `GuardedFileWrite.fsModificationDate`, `VaultChange`.
- Produces:

```swift
@MainActor @Observable
final class MeetingFileEditor {
    enum Status: Equatable {
        case loading, missing, saved
        case pending                 // typed, waiting for the idle time
        case saving
        case changedOnDisk           // a run wrote the file under unsaved text, or a save was refused as a conflict
        case failed(String)          // `KBWriterError.message(for:)`; a commit failure counts as written
    }
    /// `label` names the commit ("app: edit platform-standup/2026-12-08", `KnowledgeBaseFileWriter.performSave`).
    init(fileURL: URL, label: String, writer: KnowledgeBaseFileWriter, drafts: KBDraftStore,
         idle: Duration = .seconds(2),
         sleep: @escaping @Sendable (Duration) async throws -> Void = { try await Task.sleep(for: $0) })
    private(set) var text: String
    /// Reparsed on load, after a save and on `endEdit`, never per keystroke.
    private(set) var file: MeetingFile
    private(set) var status: Status
    var isDirty: Bool { get }
    /// Called with each save's change, for the page's undo (`VaultUndoController.register`).
    var onSaved: ((VaultChange?) -> Void)?

    /// Reads the file; a held draft for it (`KBDraftStore`) wins, with its baseline, as on the Knowledge Base page.
    func load()
    /// Replaces `lines` with `body` (`MeetingFile.replacing`), mirrors the text into the draft store, and starts
    /// the idle wait again. Returns the range the lines now take. Nothing changes while `missing` or
    /// `changedOnDisk`.
    func edit(lines: Range<Int>, body: String) -> Range<Int>
    /// `MeetingFile.replacingNotes`, then as `edit`.
    func setNotes(_ notes: String)
    /// An editor closed: reparse, then save now.
    func endEdit()
    /// Saves now when dirty, and returns when the save is done (Back and the page going call it).
    func flush() async
    /// Flushes, then reads the file again. With `changedOnDisk` it drops the unsaved text (the page asks first).
    func reload() async
    /// The Knowledge Base page's check (`KBEditorView.externalChange`): the mtime moved and the text differs ->
    /// clean: reload; dirty: `changedOnDisk`.
    func checkDisk()
    /// `.overwrite`: save against what is on disk now; `.keepEditing`: stay `changedOnDisk`; `.reload`: drop the
    /// unsaved text and load.
    func resolve(_ choice: KBEditorView.ConflictChoice) async
}
```

- [ ] **Step 1: Write `MeetingFileEditorTests`.** A temp vault with `knowledge-base/work/meetings/platform-standup/
  2026-12-08.md` (Task 1's fixture); the writer is `KnowledgeBaseFileWriter(scoutDirectory:gitService:)` with a
  recording fake `GitServiceProtocol` defined in the test file (as `LabCommitLog` in `LabWriterTests.swift`);
  `KBDraftStore()` fresh per test; `sleep` waits on a test gate (an `AsyncStream` the test yields to), so no test
  waits on a clock.

```swift
@Test func typingSavesAfterTheIdleTime()
// edit(prep[1].lines, "- Book the room"): status .pending, file on disk unchanged; open the gate; await the save:
// disk has the line, status .saved, one commit "app: edit platform-standup/2026-12-08" for that one path
@Test func typingAgainRestartsTheWait()        // two edits, gate opened once -> one write, one commit, both edits
@Test func endEditSavesAtOnce()                // edit, endEdit(), no gate -> written
@Test func flushSavesWhatIsPending()           // edit; await flush() -> written; isDirty false
@Test func notesAreSavedToTheFile()            // setNotes("Tomas needs two more days.") + flush -> file.notes
@Test func aRunsWriteIsNotOverwritten()        // (Review Focus 1)
// setNotes("Mine"); another writer adds "- Decided" under "## Synthesis" on disk; open the gate ->
// status .changedOnDisk; disk still has "- Decided" and no "Mine"; text still has "Mine"; no commit
@Test func aChangeOnDiskReloadsWhenClean()     // external write, checkDisk() -> text == disk, status .saved
@Test func aChangeOnDiskUnderAnEditIsAConflict()   // edit pending, external write, checkDisk() -> .changedOnDisk
                                                   // (Review Focus 1)
@Test func overwriteSavesMine()                // after the conflict, resolve(.overwrite) -> disk has "Mine"
@Test func reloadDropsMine()                   // resolve(.reload) -> text == disk, isDirty false
@Test func unsavedTextIsHeldAsADraft()         // after edit: drafts.draft(for: url) != nil; after the save: nil
@Test func aHeldDraftWinsOnLoad()              // a draft in the store -> load() gives the draft's text, isDirty
@Test func aMissingFileSaysSo()                // no file -> .missing; edit returns its range, nothing written
@Test func aFailedCommitStillCountsAsWritten()
// a git fake that throws -> status .failed("The change was written, but the git commit failed: ..."), isDirty false
@Test func aFileOutsideTheKnowledgeBaseIsRefused()
// fileURL under action-items/ -> after flush, status .failed("... is outside the knowledge base."), disk unchanged
```

- [ ] **Step 2: Run, see them fail.**
- [ ] **Step 3: Implement.** One save at a time, as `KBEditorView.save` does (`saveWanted` after the one in
  flight). The baseline is the disk text at load and after each successful save. A `.conflict` from the writer
  sets `changedOnDisk` and stops the idle saves until `resolve`. A `.commitFailed` marks the text saved (it is on
  disk) and shows the message. The draft store gets the text on every edit and is cleared on a successful save
  or a drop, so Quit asks while text is unsaved (`AppDelegate` checks `KBDraftStore.shared`).
- [ ] **Step 4: Run `MeetingFileEditorTests`, `KnowledgeBaseFileWriterTests`, `KBDraftSafetyTests`.** Pass.
- [ ] **Step 5: Commit.** `feat(app): a meeting file saves as you type, through the knowledge base's writer`

### Task 5: The meeting route and its breadcrumb

Model tier: integration.

**Files:**
- Create: `apps/macos/Scout/Meetings/MeetingRef.swift`
- Modify: `apps/macos/Scout/ActionItems/BriefingStack.swift` (`BriefingRoute`, `BriefingBreadcrumb`)
- Modify: `apps/macos/Scout/ActionItems/ActionItemKey.swift` (`BriefingLinkRoute`)
- Modify: `apps/macos/Scout/ActionItems/ActionItemsView.swift`, `ActionItemsView+Pages.swift` (every `.prep`)
- Modify: `apps/macos/Scout/ActionItems/Views/BriefingRail.swift` (the Prep button calls `openMeeting`)
- Test: `apps/macos/ScoutTests/ActionItems/BriefingStackTests.swift`,
  `apps/macos/ScoutTests/ActionItems/ActionItemKeyTests.swift`,
  `apps/macos/ScoutTests/Shell/BriefingPageRenderTests.swift`,
  `apps/macos/ScoutTests/Utilities/FocusContainerWindowTests+Pages.swift`

**Interfaces:**
- Consumes: `MeetingRow`, `MeetingsCatalog.resolve` (Task 2).
- Produces:

```swift
nonisolated struct MeetingRef: Hashable, Sendable {
    /// A prep link as written ("platform-standup/2026-12-08") or a vault-relative path; resolved by the page.
    let target: String
    let name: String
    /// "2026-12-08", from the target's last path component; nil when that is not a date.
    let date: String?
    let time: String?
    /// The daily file's Status cell; nil when the page is not opened from a rail row.
    let status: String?
    init(target: String, name: String, time: String?, status: String?)
    /// A rail row with a Prep link; nil without one.
    init?(row: MeetingRow)
}
// BriefingRoute: `case prep(note:meeting:)` becomes `case meeting(MeetingRef)`
nonisolated extension BriefingBreadcrumb {
    enum Root: Equatable { case dailyBriefing, meetings
        var label: String   // "Daily Briefing", "Meetings"
    }
    /// As before, plus the root and, for a meeting, the day: at depth 0 from the Daily Briefing, a meeting of
    /// `today` adds "Meetings today" (not a link) then its name; a meeting of another day adds its name (not a
    /// link) then `dayLabel(date)`. From Meetings, its name (not a link) then "Today" or `dayLabel(date)`.
    /// Deeper, a meeting adds its name. The prototype's `crumbs()`.
    static func crumbs(_ path: [BriefingRoute], root: Root = .dailyBriefing, today: String? = nil,
                       dayLabel: (String) -> String = { $0 },
                       itemTitle: (ActionItemKey) -> (section: String, title: String)?) -> [Crumb]
    /// "Mon, Dec 7" for en_US ("EEEMMMd"), through `PageDates.template`.
    static func meetingDay(_ date: String, calendar: Calendar, locale: Locale) -> String
}
// BriefingLinkRoute
/// As before, plus: a target whose last component is a date and that `resolveMeeting` finds opens `.meeting`
/// (name: the series slug until the page reads the title).
static func route(for target: String, in sections: [ActionSection],
                  resolveMeeting: (String) -> String? = { _ in nil }) -> BriefingRoute
// BriefingRail: `openNote` for meeting rows becomes `openMeeting: (MeetingRow) -> Void`
```

- [ ] **Step 1: Write the tests.**

```swift
// BriefingStackTests (dayLabel { _ in "Mon 7 Dec" }, today "2026-12-08")
@Test func meetingFromTheBriefingToday()
// [.meeting(ref "platform-standup/2026-12-08", "Platform standup")] ->
// ["Daily Briefing", "Meetings today", "Platform standup"], targets [.list, nil, nil]
@Test func meetingFromTheBriefingOnAnEarlierDay()      // (Review Focus 4)
// ref of 2026-12-07 -> ["Daily Briefing", "Platform standup", "Mon 7 Dec"], targets [.list, nil, nil]
@Test func meetingFromTheMeetingsPageToday()
// root .meetings -> ["Meetings", "Platform standup", "Today"], targets [.list, nil, nil]
@Test func meetingFromTheMeetingsPageOnAnEarlierDay()  // root .meetings, 12-07 -> [..., "Mon 7 Dec"]
@Test func noteOverAMeeting()
// [.meeting(ref), .note("people/priya")] root .meetings -> ["Meetings", "Platform standup", "Today", "priya"],
// targets [.list, nil, .depth(0), nil]
@Test func aMeetingRefReadsItsDate()           // "platform-standup/2026-12-08" -> date "2026-12-08";
                                               // "notes/kickoff" -> nil; a path ending "2026-12-08.md" -> "2026-12-08"
@Test func aRowWithoutPrepHasNoRef()           // MeetingRef(row:) with prepNote nil -> nil
// ActionItemKeyTests
@Test func aLinkToAMeetingFileOpensTheMeeting()
// route(for: "platform-standup/2026-12-08", in: [], resolveMeeting: { _ in "knowledge-base/work/..." })
// -> .meeting(target "platform-standup/2026-12-08"); with resolveMeeting nil-returning -> .note(...)
```

  Rewrite slice 2's `prepCrumbs` (now `meetingFromTheBriefingToday`), `aPrepNoteShowsItsPage` and the window
  test `aMeetingPrepLinkOpensOnTheStack` for `.meeting`; their expectations stay ("Daily Briefing", "Meetings
  today", "Platform standup"; the page body is the note page until Task 6).

- [ ] **Step 2: Run, see them fail.**
- [ ] **Step 3: Implement.** `ActionItemsView` passes `today:` (the `yyyy-MM-dd` of `now()`) and
  `dayLabel: { BriefingBreadcrumb.meetingDay($0, calendar:locale:) }` to `crumbs`, draws `.meeting` with
  `BriefingNotePage(target: ref.target, ...)` for now, and `openNote` passes
  `resolveMeeting: { MeetingsCatalog.resolve($0, scoutDirectory: scoutDirectory) }` (a few `fileExists`, only on
  a click). The rail's Prep button calls `openMeeting(row)`, which pushes `.meeting(MeetingRef(row:)!)`.
- [ ] **Step 4: Run `BriefingStackTests`, `ActionItemKeyTests`, `BriefingPageRenderTests`,
  `FocusContainerWindowTests`, `BriefingLayoutTests`.** Pass. `grep -rn "\.prep(" apps/macos` finds nothing.
- [ ] **Step 5: Commit.** `refactor(app): a meeting is its own page route, with the prototype's breadcrumb`

### Task 6: The meeting page

Model tier: design judgment.

**Files:**
- Create: `apps/macos/Scout/Meetings/MeetingPage.swift`
- Create: `apps/macos/Scout/Meetings/SpaceChip.swift`
- Modify: `apps/macos/Scout/ActionItems/ActionItemsView+Pages.swift` (`.meeting` draws `MeetingPage`)
- Modify: `apps/macos/Scout/Shell/MainWindowView.swift` (`.actionItems` case adds
  `.environmentObject(appState.knowledgeBaseWriterBox)`)
- Test: `apps/macos/ScoutTests/Meetings/MeetingPageTests.swift`,
  `apps/macos/ScoutTests/Meetings/MeetingPageRenderTests.swift`

**Interfaces:**
- Consumes: `MeetingFile`, `MeetingsCatalog` (`resolve`, `lastMeeting`, `spaceLabel`), `MeetingFileEditor`,
  `MeetingRef`, `BriefingPageFrame`, `BriefingPageHeader`, `BriefingPageColumns` (side 270), `PageSectionLabel`,
  `PageFactList`, `PageLinkRow`, `MarkdownBodyView`, `KBNoteRequest.fallbackURL(for:)`,
  `KBEditorView.obsidianURL(forRelativePath:)`.
- Produces:

```swift
struct SpaceChip: View { let space: String }   // MeetingsCatalog.spaceLabel(space) in `.dsChip`, neutral colour

struct MeetingPage: View {
    // inputs: ref, scoutDirectory, today ("yyyy-MM-dd"), crumbs, onBack, onCrumb,
    // openNote: (String) -> Void, openInKnowledgeBase: (String) -> Void,
    // saveIdle: Duration = .seconds(2), startsEditingPart: Int? = nil (test seam for Task 7)
    /// Time, Attendees, Space, Last meeting, Status, in that order; a fact with no value is left out.
    static func facts(file: MeetingFile, ref: MeetingRef, space: String?, lastMeeting: String?,
                      dayLabel: (String) -> String) -> [(label: String, value: String)]
    /// The header's tags: "Today 09:30" or "Mon 7 Dec 09:30" (the time from the file, else the ref), then the
    /// ref's status when it has one.
    static func headerTags(file: MeetingFile, ref: MeetingRef, today: String, dayLabel: (String) -> String)
        -> [String]
    /// The title: the file's `# ` title, else the ref's name.
    static func title(file: MeetingFile, ref: MeetingRef) -> String
    /// "No meeting file matches platform-standup/2026-12-08."
    static func missingLine(_ ref: MeetingRef) -> String
}
```

  Only `MeetingPage` declares `@EnvironmentObject var writerBox: KnowledgeBaseWriterBox` (and `vaultUndo`), so
  `ActionItemsView` hosts in tests without it as long as no meeting page is shown, as `BriefingNotePage` does
  for `KnowledgeBaseService`.

- [ ] **Step 1: Write `MeetingPageTests`** (calendar Gregorian, `UTC`, `en_US`; dayLabel `{ _ in "Mon 7 Dec" }`).

```swift
@Test func factsListWhatTheFileHas()
// template file, ref status "upcoming", space "work", last "2026-12-01" ->
// [("Time","09:30"), ("Attendees","Alex, Priya"), ("Space","Work"), ("Last meeting","Mon 7 Dec"), ("Status","upcoming")]
@Test func factsWithoutStatusOrHistory()       // ref status nil, last nil -> no "Status", no "Last meeting"
@Test func headerTagsToday()                   // date == today -> ["Today 09:30", "upcoming"]
@Test func headerTagsOnAnEarlierDay()          // -> ["Mon 7 Dec 09:30"]
@Test func theTitleComesFromTheFile()          // "Platform standup" from "# Platform standup \u{2014} ..."; no
                                               // heading -> the ref's name
```

- [ ] **Step 2: Write `MeetingPageRenderTests`** (`AccessibilityTree.nodes(of:size:)` on `ActionItemsView` at
  1280 x 860 with the environment objects `BriefingPageRenderTests` injects plus `knowledgeBaseWriterBox`; the
  `SmokeVault` day is 2026-06-15, so the meeting file is
  `knowledge-base/work/meetings/platform-standup/2026-06-15.md` with Task 1's template body).

```swift
@Test func aMeetingPageShowsPrepNotesAndSynthesis()
// startingRoute .meeting(ref "platform-standup/2026-06-15", "Platform standup"): crumbs "Daily Briefing",
// "Meetings today", "Platform standup"; title "Platform standup"; texts "Prep", "Suggested Talking Points",
// "Notes", "Synthesis", "Not written yet. Scout fills this in on the next consolidation run after the meeting.",
// "Details", "Time", "09:30", "Attendees", "Alex, Priya", "Space", "Work",
// "knowledge-base/work/meetings/platform-standup/2026-06-15.md"; buttons "Open in Knowledge Base",
// "Reload from disk", "Note actions"
@Test func aWrittenSynthesisShowsItsTable()    // Synthesis with the Decisions table -> "Decision", "Owner"
@Test func anEmptyPartInvitesWriting()         // "Nothing here yet. Double-click to write."
@Test func aMeetingWithoutAFileSaysSo()        // ref "nobody/2026-06-15" -> "No meeting file matches
                                               // nobody/2026-06-15." and "Back"; no "Prep"   (Review Focus 2)
@Test func theStatusComesFromTheRow()          // ref status "upcoming" -> fact "Status"; nil -> none
```

- [ ] **Step 3: Run both suites, see them fail.**
- [ ] **Step 4: Build `MeetingPage`** in `BriefingPageFrame`, block by block from `openMeeting`:
  - **Header** (`.mh`): `BriefingPageHeader` with a `DS.Ink.p3` dot, the title in `.display` serif, meta:
    `SpaceChip`, then each `headerTags` entry as `.dsTag(.mono)`.
  - **Main column** (`.dcol`, `BriefingPageColumns`):
    - the file line (`.kbfile`): the vault-relative path in `.caption` `DS.Ink.p3`, then the save status (Task 7)
      after it on the same line;
    - the Prep head (`.prephead`): `PageSectionLabel("Prep")` filling the row, then an icon button "Reload from
      disk" (`arrow.clockwise`) and a `Menu` "Note actions" (`ellipsis`) with "Reveal in Finder" and "Open in
      Obsidian";
    - the Prep box (`.kbdoc`): one `.editorialCard` holding every `PrepPart`: its heading in the label style the
      prototype's `.kbl.h3` has (uppercase, `DS.Ink.p2`, the same look as `PageSectionLabel`), then its body
      in `MarkdownBodyView` at the page's body size (15/1.55 in the prototype), or "Nothing here yet.
      Double-click to write." in italic `DS.Ink.p3`. In a file without `## Prep`, the same parts under the same
      head;
    - the hint (`.src`): "Double-click a section to edit it. Changes save as you type." (the prototype's "Editing
      covers the Prep block only." is left out: Notes is edited too);
    - Notes (`.prepsec`): `PageSectionLabel("Notes")` with the sublabel "from the meeting; kept in the Notes
      section of this file, which Scout reads when it writes the synthesis" in the label's `.c` style; in this
      task the notes as text (Task 7 makes it the text area);
    - Synthesis: `PageSectionLabel("Synthesis")` with "written by Scout after the meeting"; `MarkdownBodyView`
      of `file.synthesis`, or the "Not written yet..." line in `DS.Ink.p3`.
  - **Side column** (`.drail`, 270): "Details" as `PageFactList(facts)`; then a `PageLinkRow` "Open in Knowledge
    Base" with the sublabel "with the file tree, links and graph", calling `openInKnowledgeBase(path)`.
  - **States:** resolving (`MeetingsCatalog.resolve` in `.task(id: ref)`, off the main actor) shows a
    `ProgressView`; no file shows `missingLine` in `.headline` serif with an "Open in Obsidian" link to
    `KBNoteRequest.fallbackURL(for: ref.target)`; a found file builds the `MeetingFileEditor` (writer from
    `writerBox.writer`, drafts `KBDraftStore.shared`, label `"<slug>/<date>"`) and calls `load()`.
  - **Links:** the page sets `.environment(\.openKBNote, ...)` to `openNote` the way `ActionItemPage` does, so a
    `[[wikilink]]` in Prep or Synthesis opens on the stack.
  - **Keys:** `dsFocusContainer` on the page and Esc to Back through `BriefingPageKeys`, `PageClickKeys` and the
    page slot's holder exactly as `BriefingNotePage` does.
- [ ] **Step 5: Run `MeetingPageTests`, `MeetingPageRenderTests`, `BriefingPageRenderTests`, `PageLayoutTests`,
  `TabViewSmokeTests` and the style guard suites.** Pass. `PageLayoutTests` checks the page sets no minimum height.
- [ ] **Step 6: Commit.** `feat(app): a meeting opens as a page with its prep, notes and synthesis`

### Task 7: Editing on the meeting page

Model tier: design judgment.

**Files:**
- Create: `apps/macos/Scout/Meetings/PrepPartView.swift` (a part, read and edited)
- Create: `apps/macos/Scout/Meetings/MeetingTextEditor.swift` (the growing text area, two styles)
- Create: `apps/macos/Scout/Meetings/MeetingPageKeys.swift`
- Modify: `apps/macos/Scout/Meetings/MeetingPage.swift`
- Modify: `apps/macos/ScoutTests/Utilities/FocusContainerGuardTests.swift` (if a new ring is drawn)
- Test: `apps/macos/ScoutTests/Meetings/MeetingPageKeysTests.swift`,
  `apps/macos/ScoutTests/Meetings/MeetingPageTests.swift`,
  `apps/macos/ScoutTests/Utilities/FocusContainerWindowTests+Meetings.swift`

**Interfaces:**
- Consumes: `MeetingFileEditor` (Task 4), `MeetingPage` (Task 6), `KBEditorView.changedOnDiskBanner(...)`,
  `KBEditorView.ConflictChoice`, `KBEditorView.ReloadChoice`, `VaultUndoController.register(.restoring...)` as
  `KBEditorView.registerUndo` calls it.
- Produces:

```swift
struct MeetingTextEditor: View {
    enum Style { case part, notes }   // part: mono at the label size, the cobalt ring (`.secedit`);
                                      // notes: serif body 15, min height 96, raised field (`.notesarea`)
    // text: Binding<String>, focus: FocusState<Bool>.Binding, placeholder: String?, onEscape: () -> Void
    // Grows with its text (a TextEditor over a hidden Text of the same text that sets the height); never
    // scrolls inside itself, the page scrolls.
}
struct PrepPartView: View {
    // part, editing: Bool, onBeginEdit: () -> Void, onEdit: (String) -> Void, onEndEdit: () -> Void
    // read: the heading and the body; a double-click on the body (`.onTapGesture(count: 2)`) or the
    // accessibility action "Edit" begins; the hover wash of `.kbsec:hover` (`DS.Paper` sunk), help
    // "Double-click to edit this section"
}
nonisolated enum MeetingPageKeys {
    enum Action: Equatable { case back }
    /// Esc goes back only when no editor has the keys; any other key is never the page's.
    static func action(for key: KeyEquivalent, modifiers: EventModifiers, editing: Bool) -> Action?
}
extension MeetingPage {
    /// "Saving…" while pending or saving, "Saved" once saved after an edit on this page, "" before any edit,
    /// "Changed on disk" and the failure message as they are.
    static func statusLine(_ status: MeetingFileEditor.Status, editedHere: Bool) -> String
    /// Under the Notes area: "Saved as you type. No button needed." while the notes are empty, else the status.
    static func notesLine(_ status: MeetingFileEditor.Status, notesEmpty: Bool, editedHere: Bool) -> String
}
```

- [ ] **Step 1: Write the pure tests.**

```swift
// MeetingPageKeysTests
@Test func escapeGoesBackWhenNothingIsEdited()   // editing false: .escape -> .back
@Test func escapeInAnEditorIsNotBack()           // editing true: .escape -> nil
@Test func lettersAreNeverThePages()             // "d", "s", "r" -> nil either way
// MeetingPageTests
@Test func statusLines()
// .pending -> "Saving…"; .saved, editedHere true -> "Saved"; .saved, false -> ""; .changedOnDisk ->
// "Changed on disk"; .failed("x") -> "x"
@Test func notesLineInvitesWhenEmpty()           // notesEmpty -> "Saved as you type. No button needed."
```

- [ ] **Step 2: Write the window tests** in `FocusContainerWindowTests+Meetings.swift`, hosting `ActionItemsView`
  with `startingRoute: .meeting(...)` on a temp vault, the writer with a recording git fake, and the page built
  with `saveIdle: .milliseconds(50)`. The harness cannot fire SwiftUI taps (slice 2 ledger), so editing starts
  through `startsEditingPart`.

```swift
@Test func typingInAPartSavesTheFile()
// startsEditingPart: 1; type "- Book the room"; wait for the save -> disk has the line under
// "### Open Action Items from Last Session"; one commit
@Test func escInAPartEndsTheEditNotThePage()
// editing, Esc -> no text area, crumbs still end in "Platform standup", the edit saved at once
@Test func aSecondEscGoesBack()                  // then Esc -> the list shows
@Test func typingDInNotesIsText()                // focus the Notes area, type "d" -> the notes end in "d", page stays
@Test func notesSaveAsYouType()                  // type "Tomas needs two more days." -> after the idle, the
                                                 // file's Notes has it under the comment line
@Test func aChangeOnDiskWhileEditingShowsTheBanner()   // (Review Focus 1)
// type into Notes; before the idle, another write adds "- Decided" under Synthesis -> the banner's "Reload…"
// shows, disk keeps "- Decided", nothing committed
@Test func backSavesWhatIsPending()              // type, press Back at once -> after Back, disk has the text
@Test func longNotesScrollThePage()              // 400 lines of notes: the breadcrumb's "Back" stays hittable,
                                                 // the text area's height exceeds the window  (Review Focus 5)
```

- [ ] **Step 3: Run, see them fail.**
- [ ] **Step 4: Implement.**
  - `MeetingPage` holds `editingPart: (index: Int, lines: Range<Int>)?`. Beginning an edit ends any other first
    (`endEdit`). Each keystroke calls `editor.edit(lines:body:)` and keeps the returned range; the parts are
    reparsed only on `endEdit` (Decision 9). Focus leaving the editor or Esc ends the edit.
  - Notes: `MeetingTextEditor(.notes)` with placeholder "Write notes during or after the meeting…"; its text is
    `file.notes` at load and after a reload; each change calls `setNotes`; focus leaving it calls `endEdit`; Esc
    gives the keys to the page.
  - The status line and the notes line from `statusLine` / `notesLine`.
  - `changedOnDisk` shows `KBEditorView.changedOnDiskBanner(name: <file name>, saveMine: { resolve(.overwrite) },
    reload: ...)` above the Prep box; Reload with `changedOnDisk` asks with the Knowledge Base's `ReloadChoice`
    confirmation first.
  - `editor.onSaved` registers each change with `vaultUndo` as `KBEditorView.registerUndo` does.
  - `editor.checkDisk()` on `knowledgeBase.objectWillChange` (one main-queue hop later) and on
    `NSApplication.didBecomeActiveNotification`, as `KBEditorView` does. The page reads
    `@EnvironmentObject KnowledgeBaseService` only for this; `ActionItemsView` already has it (slice 2 Task 6).
  - Back and `.onDisappear` start `Task { await editor.flush() }`; Back does not wait.
  - Keys: the page's `.onKeyPress(.escape)` goes through `MeetingPageKeys.action` with `editing` true while a part
    or the Notes area has focus; the text areas publish `CommentEditorFocusedKey` so nothing on the page reads
    their keys.
- [ ] **Step 5: Run `MeetingPageKeysTests`, `MeetingPageTests`, `MeetingPageRenderTests`,
  `FocusContainerWindowTests`, `FocusContainerGuardTests`, `FieldStyleGuardTests`, `ShortcutLabelGuardTests`
  and the other style guards.** Pass. In a Debug build on a temp vault: double-click a part, type, wait two
  seconds, check `git log -1` in the temp vault shows `app: edit platform-standup/<date>`.
- [ ] **Step 6: Commit.** `feat(app): prep and notes are edited in place on the meeting page and save as you type`

### Task 8: Meetings in the sidebar

Model tier: mechanical.

**Files:**
- Modify: `apps/macos/Scout/Shell/MainWindowView.swift` (`SidebarItem`, `workPages`, `statusLabel`, `detail`,
  a home request for Meetings)
- Modify: `apps/macos/Scout/Shell/GoCommands.swift` (`title`, `systemImage`, `goShortcutKey`,
  `accessibilityIdentifier`, the comments that name ⌘1 to ⌘8)
- Modify: `apps/macos/Scout/Shell/SidebarView.swift`, `apps/macos/Scout/ScoutApp.swift` (comments naming ⌘8)
- Create: `apps/macos/Scout/Meetings/MeetingsView.swift` (the page's header only, filled in Task 9)
- Modify: `apps/macos/ScoutTests/Shell/AccessibilityFoundationTests.swift`,
  `apps/macos/ScoutTests/Shell/MainWindowViewGateTests.swift`, and every test that pins a Go key or the page count
  (`grep -rn "goShortcutKey\|allCases.count\|⌘[2-9]" apps/macos/ScoutTests`)
- Test: `apps/macos/ScoutTests/Shell/TabViewSmokeTests.swift`

**Interfaces:**
- Produces: `SidebarItem.meetings`, second in `workPages`:
  `[.actionItems, .meetings, .sessions, .lab, .knowledgeBase]`; title "Meetings", `systemImage` "calendar",
  `statusLabel` "meetings", `accessibilityIdentifier` "sidebar-meetings", Go keys: Daily Briefing 1, Meetings 2,
  Sessions 3, Lab 4, Knowledge Base 5, Control Center 6, Health 7, Schedules 8, Changes 9.
  `MainWindowView.homeRequest(after:for:current:) -> Int` (bumps when `request == page`), used for both
  `.actionItems` and `.meetings`; `briefingHomeRequest` calls it.

- [ ] **Step 1: Update the tests.** In `AccessibilityFoundationTests.goShortcutsFollowTheSidebar`:
  `allCases.count == 9`, `meetings.goShortcutKey == "2"`, `lab.goShortcutKey == "4"`,
  `knowledgeBase.goShortcutKey == "5"`, `changes.goShortcutKey == "9"`, comment "Nine pages, keys 1 to 9". In
  `labRowReplacesResearch`: `"4"`, and add `.meetings` to its exhaustive switch. Add:

```swift
@Test("Meetings is the second page, at ⌘2")
func meetingsIsSecond() {
    #expect(SidebarItem.workPages[1] == .meetings)
    #expect(SidebarItem.meetings.title == "Meetings")
    #expect(SidebarItem.meetings.accessibilityIdentifier == "sidebar-meetings")
}
// MainWindowViewGateTests
@Test func goingToMeetingsAsksItToShowTheList() {
    #expect(MainWindowView.homeRequest(after: .meetings, for: .meetings, current: 2) == 3)
    #expect(MainWindowView.homeRequest(after: .lab, for: .meetings, current: 2) == 2)
}
// TabViewSmokeTests: the Meetings page renders on an empty vault with the heading "Meetings"
```

- [ ] **Step 2: Run, see them fail.**
- [ ] **Step 3: Implement.** `MeetingsView(scoutDirectory:homeRequest:openKBNote:)` draws only the page header
  for now: "Meetings" as the page title (the `.head h1` size every page uses) and the subtitle "Every meeting
  series Scout tracks. Each meeting has one file with its prep, your notes and Scout's synthesis." The `detail`
  switch injects `appState.knowledgeBaseService` and `appState.knowledgeBaseWriterBox`.
- [ ] **Step 4: Run `AccessibilityFoundationTests`, `MainWindowViewGateTests`, `TabViewSmokeTests`, `ViewSmokeTests`,
  `ShortcutLabelGuardTests` and whatever the grep in Files found.** Pass.
- [ ] **Step 5: Commit.** `feat(app): Meetings in the sidebar, at ⌘2`

### Task 9: The Meetings page

Model tier: design judgment.

**Files:**
- Modify: `apps/macos/Scout/Meetings/MeetingsView.swift`
- Create: `apps/macos/Scout/Meetings/MeetingRowView.swift`
- Test: `apps/macos/ScoutTests/Meetings/MeetingsViewTests.swift`,
  `apps/macos/ScoutTests/Meetings/MeetingsPageRenderTests.swift`,
  `apps/macos/ScoutTests/Utilities/FocusContainerWindowTests+Meetings.swift`

**Interfaces:**
- Consumes: `MeetingsCatalog` (Task 2), `MeetingRef`, `BriefingBreadcrumb.Root.meetings` (Task 5), `MeetingPage`
  (Task 6), `BriefingStack`, `BriefingPageFrame`, `BriefingNotePage`, `PageSlotHolder`, `SpaceChip`,
  `EditorialSegmentedControl`, `ShowMoreRow`.
- Produces:

```swift
// MeetingsView(scoutDirectory:startingRoute:homeRequest:openKBNote:now:)
extension MeetingsView {
    /// Today (or a later day): "prep ready", or "synthesis written" once it has one; an earlier day:
    /// "synthesis written" or "no synthesis"; then "1 note" / "N notes" when it has notes. Nothing without a summary.
    static func rowTags(_ meeting: MeetingsCatalog.Meeting, today: String) -> [String]
    static func countLabel(_ count: Int) -> String               // "1 meeting", "3 meetings"
    /// The newest `MeetingsCatalog.readPerSeries` until "Show all" is asked for.
    static func shown(_ series: MeetingsCatalog.Series, showAll: Bool) -> [MeetingsCatalog.Meeting]
    /// Today's meetings and the series in `space` (nil: all).
    static func filtered(_ catalog: MeetingsCatalog, space: String?)
        -> (today: [MeetingsCatalog.Meeting], series: [MeetingsCatalog.Series])
    /// The ref a row opens: target the path, name the series name, time from the summary, no status.
    static func ref(_ meeting: MeetingsCatalog.Meeting, series: MeetingsCatalog.Series) -> MeetingRef
}
struct MeetingRowView: View   // when, title, meta (SpaceChip + tags), chevron; one Button, `.plainHit`
```

- [ ] **Step 1: Write `MeetingsViewTests`.**

```swift
@Test func todayIsPrepReady()                    // summary without synthesis, date == today -> ["prep ready"]
@Test func anEarlierMeetingSaysWhetherItHasASynthesis()   // ["synthesis written", "2 notes"]; ["no synthesis"]
@Test func oneNoteIsSingular()                   // noteCount 1 -> "1 note"
@Test func noSummaryNoTags()                     // summary nil -> []
@Test func countLabels()                         // 1 -> "1 meeting", 3 -> "3 meetings"
@Test func aSeriesShowsTenUntilAsked()           // 12 meetings: shown(false).count == 10, shown(true).count == 12
@Test func aSpaceFiltersTodayAndSeries()         // space "personal" -> only priya-1-1 in both
@Test func aRowOpensItsFile()                    // ref(...).target == meeting.path, name == series.name
```

- [ ] **Step 2: Write `MeetingsPageRenderTests`** (`MeetingsView` on a temp vault built as in Task 2, today
  injected as 2026-12-08 through `now`).

```swift
@Test func theListShowsTodayAndSeries()
// "Meetings", the subtitle, "Today" with count "2", rows "Platform standup" with "09:30" and "prep ready",
// "Series" with "3", "Platform standup" with "2 meetings" and "matches \"platform standup\"", "board-call"
// with "0 meetings"; rows of the open series: "Today 09:30" and "Tue, Dec 1"
@Test func theSpaceFilterShowsWithTwoSpaces()    // buttons "All", "Work", "Personal", "Svj"; one space -> none
@Test func anEmptyVaultSaysSo()                  // "Scout tracks no meetings yet. A briefing run adds a series
                                                 // when a recurring meeting is on your calendar."  (Review Focus 2)
@Test func aDayWithoutMeetingsSaysSo()           // today with no file -> "No tracked meetings in this space today."
@Test func aMeetingPageFromMeetingsHasItsOwnCrumbs()
// startingRoute .meeting(ref of today's standup) -> crumbs "Meetings", "Platform standup", "Today"
```

- [ ] **Step 3: Write the window test** `aRowOpensItsMeetingAndEscReturns` (press the "Platform standup" row's
  button through its accessibility press, the page's crumbs show, Esc, the list shows with the row's button the
  first responder's neighbour, as `backPutsTheCursorOnTheRow` checks for the Daily Briefing).
- [ ] **Step 4: Run, see them fail.**
- [ ] **Step 5: Build the page**, block by block from `renderM` and `#meetingsPg`:
  - the page header from Task 8; under it a scrolling column with the prototype's 22 pt gap between blocks;
  - the space switch (`.seg`): `EditorialSegmentedControl` with "All" and `spaceLabel` of each of
    `catalog.spaces`, left-aligned, only when there are two or more spaces;
  - "Today" (`h2.sh`: the section label style with its count) and one `.editorialCard` list of
    `MeetingRowView`s separated by `EditorialRule`: a 96 pt "when" column (`.label` mono `DS.Ink.p2`), the title
    in serif at the row-title size the List's rows use less one step (15.5 vs 17 in the prototype), the meta line
    (`SpaceChip`, `rowTags` as `.dsTag(.mono)`) and a trailing chevron; or the empty line;
  - "Series" with its count, then one card per series (`.series`): a header button with a chevron that turns
    when open, the name in serif at the rail card title size (17), `SpaceChip`, `countLabel` as a tag and
    `matches "<match>"` as a tag at the trailing edge (left out when `match` is nil); open by default when the
    series has a meeting today; inside, rows with "Today 09:30" or the day (`meetingDay`), newest first, and a
    `ShowMoreRow` "Show all N" past ten;
  - the page stack: `@State stack = BriefingStack()` seeded from `startingRoute`, the list under a `ZStack` with
    the page over it (opacity, disabled and hidden from accessibility under a page, as `ActionItemsView`), the
    page slot's `PageSlotHolder` for Esc between pages; `.meeting` draws `MeetingPage`, `.note` draws
    `BriefingNotePage`; crumbs with `root: .meetings`; `homeRequest` pops to the list;
  - loading: `MeetingsCatalog.load` in `.task(id: knowledgeBase.indexGeneration)` off the main actor (the
    watcher's rescans refresh the list), after `knowledgeBase.load()` on appear; the first load shows a
    `ProgressView`.
- [ ] **Step 6: Run `MeetingsViewTests`, `MeetingsPageRenderTests`, `FocusContainerWindowTests`,
  `AccessibilityFoundationTests`, `PageLayoutTests`, `TabViewSmokeTests` and the style guards.** Pass.
- [ ] **Step 7: Commit.** `feat(app): the Meetings page lists today's meetings and every series`

### Task 10: The rail's meeting rows open the meeting page

Model tier: integration.

**Files:**
- Modify: `apps/macos/Scout/ActionItems/Views/BriefingRail.swift` (`MeetingsCard.meetingRow`, `Content`)
- Modify: `apps/macos/Scout/ActionItems/ActionItemsView.swift` (`refreshRail`, `rail(_:)`)
- Test: `apps/macos/ScoutTests/Shell/BriefingPageRenderTests.swift`,
  `apps/macos/ScoutTests/ActionItems/BriefingLayoutTests.swift`,
  `apps/macos/ScoutTests/Utilities/FocusContainerWindowTests+Pages.swift`

**Interfaces:**
- Consumes: `MeetingRef(row:)`, `MeetingsCatalog.resolve`, `SpaceChip`, `MeetingPage`.
- Produces: `BriefingRail.Content.meetingSpaces: [Int: String]` (row id to space key, filled in `refreshRail` from
  `MeetingsCatalog.resolve`, never in `body`);
  `BriefingRail.MeetingsCard.rowLabel(_ row: MeetingRow) -> String` ("Platform standup, 09:30, open the meeting").

- [ ] **Step 1: Write the tests.**

```swift
// BriefingLayoutTests
@Test func aMeetingRowNamesItselfForVoiceOver()   // rowLabel -> "Platform standup, 09:30, open the meeting"
// BriefingPageRenderTests (the SmokeVault day file's Meetings table has a Platform standup row with
// [[platform-standup/2026-06-15|prep]] and a "Client check-in" row with an empty Prep cell)
@Test func aMeetingRowIsOneButton()     // a button labelled rowLabel(...); no "Prep for ..." button; text "Prep"
@Test func aRowWithoutPrepIsNotAButton()  // "No prep file" text; no button for "Client check-in" (Review Focus 2)
@Test func aRowShowsItsSpace()          // "Work" on the standup's row once the file exists
```

  Window tests in `FocusContainerWindowTests+Pages.swift`: rename `aMeetingPrepLinkOpensOnTheStack` to
  `aMeetingRowOpensTheMeetingPage` (press the row; crumbs "Daily Briefing", "Meetings today", "Platform
  standup"; texts "Prep", "Notes", "Synthesis"; `appState.requestedSidebar` stays nil) and add
  `anEarlierDaysMeetingOpensThatDaysFile` (`startingOn` the day before, whose file links
  `[[platform-standup/2026-06-14|prep]]`: crumbs "Daily Briefing", "Platform standup", the day; the Notes area
  is there and takes text; Review Focus 4).

- [ ] **Step 2: Run, see them fail.**
- [ ] **Step 3: Build the row from the prototype's `.mt`:** the time column (`.label` mono, 44 pt), then the name
  (body, medium), the prep line ("Prep" in the link style as text, not a button, then the status tag), the
  `SpaceChip` under it when known, and a trailing chevron centred on the row. A row with a Prep link is one
  `Button` (`.plainHit`, `.contentShape(Rectangle())`) labelled `rowLabel`, its name turning to the link colour
  on hover (the row's own `@State`); a row without one keeps "No prep file" and is not a button, with no
  chevron.
- [ ] **Step 4: Run `BriefingLayoutTests`, `BriefingPageRenderTests`, `FocusContainerWindowTests`, `PageLayoutTests`
  (including `archivedMeetingsAndGrowthOnlyDigestKeepTheirCards`), `PerfHarnessTests`.** Pass.
- [ ] **Step 5: Commit.** `feat(app): a meeting row in the Daily Briefing opens the meeting page`

### Task 11: Changelog, full run, compare with the prototype

Model tier: mechanical.

**Files:**
- Create: `apps/macos/changelog.d/daily-briefing-slice-3.added.md`
- Create: `apps/macos/changelog.d/daily-briefing-slice-3.changed.md`

- [ ] **Step 1: Write `daily-briefing-slice-3.added.md`:**

```markdown
- **A Meetings page** in the sidebar, at ⌘2 (`Scout/Meetings/`). It lists today's meetings and every meeting series Scout tracks, each with its dated meetings, a space chip, how many meetings it has and its calendar match. A space switch shows when meetings sit in more than one space.
- **A meeting opens as a page** with its Prep, Notes and Synthesis, from the Meetings page, from a meeting row in the Daily Briefing and from any link to a meeting file. Double-click a part of the prep to edit it as Markdown; write notes in the Notes box. Both save as you type, two seconds after you stop or as soon as you leave the box, through the same checked and committed write as the Knowledge Base page. If a run changes the file while you edit, the page says so and nothing is overwritten. Synthesis is read only.
- Tables in a context note or a meeting's synthesis are drawn as tables.
```

- [ ] **Step 2: Write `daily-briefing-slice-3.changed.md`:**

```markdown
- **Go menu shortcuts after the Daily Briefing move down by one** (`Scout/Shell/`): Meetings is ⌘2, Sessions ⌘3, Lab ⌘4, Knowledge Base ⌘5, Control Center ⌘6, Health ⌘7, Schedules ⌘8 and Changes ⌘9.
- A meeting row in the Daily Briefing's rail is one button that opens the meeting page; it shows the meeting's space. A row with no prep file is not clickable.
```

- [ ] **Step 3: Check the fragments** from `plugin/engine` with the engine's venv (create it with
  `python3 -m venv .venv && .venv/bin/pip install -e .` if missing):
  `.venv/bin/python -m scout.scripts.changelog check`. Expected: no errors.
- [ ] **Step 4: Run the full suite as CI does** (the two commands in Global Constraints) and
  `apps/macos/scripts/check-coverage.sh`. All pass, bar the known locale failure in
  `ControlCenterPlaceholderTests`; coverage at or above `scripts/coverage-floor.txt`.
- [ ] **Step 5: Compare with the prototype** in a Debug build ("Scout Dev") against a vault, read only for the
  owner's vault (open pages, never type into one), editing only in a temp vault. Block by block:
  - sidebar: Meetings second, the calendar icon, ⌘2;
  - Meetings page: header and subtitle, space switch, "Today" list (when column, title, space chip, tags,
    chevron), "Series" cards (chevron, name, chip, count, matches, open with today's meeting, rows by day,
    "Show all");
  - meeting page: breadcrumb from each way in (Meetings, rail today, rail on an earlier day, a link), header
    (dot, title, chip, day and time, status), the file line with the save status, the Prep head with Reload and
    the menu, the Prep box (part headings, bodies, the empty-part line, hover wash, double-click into the mono
    editor with the ring), the hint, Notes (sublabel, the text area, its line), Synthesis (bullets and tables,
    or the not-written line), side column (Details, Open in Knowledge Base), a missing file;
  - rail: meeting rows as the prototype's `.mt` (time, name, Prep, status, chip, chevron, no-prep rows);
  - behaviour: typing, the two-second save and its commit in the temp vault, Esc in an editor then Esc again,
    Back with text pending, a write from outside while typing (`echo >> file` in the temp vault).
  List every difference in the ledger; fix the ones this plan covers, leave the ones under "What this slice
  leaves alone".
- [ ] **Step 6: Commit.** `docs(app): changelog for the Meetings pages`

## Decisions

1. Meetings is the second sidebar page, ⌘2, and the pages after it move down one key to ⌘9 (prototype order; nine digits are enough). Cost if wrong: ⌘2 to ⌘8 muscle memory changes; reverting is one switch and the test.
2. The UI says "meeting" where the prototype says "session" ("3 meetings", "Last meeting", the Meetings subtitle), because `CONTEXT.md` reserves "session" for a Claude Code conversation. Cost if wrong: three strings.
3. The app finds meetings itself, from the registry table and the `knowledge-base/<space>/meetings/<slug>/` folders; no engine command lists them, and the folder shape is the phase's contract and the layout fixture's `space_paths.meetings`. Cost if wrong: when the engine publishes a meetings list, `MeetingsCatalog.load` becomes a reader of it.
4. A prep link is resolved on the filesystem first (`slug/date` under each space), not through the knowledge-base index, so a meeting opens before the index is built. Cost if wrong: a file outside the phase's folder shape shows "No meeting file matches"; the index fallback is a few lines.
5. A meeting page is editable on every day, including from an earlier day's rail: the read-only rule covers the daily action-items file, and a meeting file is a knowledge-base note whose notes are often written after the day. Cost if wrong: one flag on the page.
6. Saves go through `KnowledgeBaseFileWriter.save`, the Knowledge Base page's path, with its safety rules (inside the knowledge base, never the Lab, byte baseline conflict check, atomic replace, a scoped commit "app: edit <slug>/<date>"); a save runs two seconds after the last keystroke and at once when an editor closes or the page goes, one commit per save (engine-work.md section 5: not per keystroke, on idle or on leaving). Cost if wrong: a long note-taking meeting makes a dozen commits; a longer idle is one constant.
7. Unsaved text is held in `KBDraftStore.shared`, so Quit asks while a save is pending and a reopened page restores it, as on the Knowledge Base page. Cost if wrong: a draft can outlive the page; the store already handles that.
8. A change on disk is handled as the Knowledge Base page does: clean text reloads silently; unsaved text or a refused save shows the changed-on-disk banner with its three choices, and saving pauses until one is picked. Cost if wrong: a rarer silent reload path would need its own rule.
9. An open part editor replaces exactly its own lines and tracks the range as it grows; the file is reparsed only when the edit ends (the prototype's `editSec`). Cost if wrong: a heading typed inside a part becomes its own part only after the edit closes.
10. HTML comment lines under `## Notes` stay in the file above the notes and never show in the Notes box. Cost if wrong: an invisible placeholder left in the file.
11. A file without `## Notes` gets one on the first note, before `## Synthesis` (after a `***` when the file uses them) or at the end. Cost if wrong: the order differs from the template only in files that already did.
12. Prep and Synthesis are drawn natively with `MarkdownBodyView` (which gains tables), not in the web reader, because section editing needs a native editor and the prototype's page is native blocks. Cost if wrong: Markdown the native renderer lacks (images, footnotes) shows as text; the web reader can take the Synthesis back.
13. A meeting's space comes from its folder and shows as a neutral chip labelled by capitalising the key ("Svj"); the Meetings page has the prototype's space switch. The layout contract has no display names, and the design system has no space colours. Cost if wrong: a label that reads oddly until the contract slice adds names.
14. Status ("upcoming", "done") shows only when the page is opened from a rail row; the Meetings page's rows show the prototype's file-based tags. Cost if wrong: one more field once the engine writes status into the file.
15. A series lists its ten newest meetings with "Show all N", and only those files are read. Cost if wrong: one click for older meetings.
16. The Meetings page reuses `BriefingStack`, `BriefingPageFrame` and the page slot's Esc holder with a breadcrumb rooted at "Meetings"; a note linked from a meeting opens on that stack, and a link to another action item's context note opens as a note there (the Meetings page has no day's action items). Cost if wrong: the root becomes a protocol later.
17. Esc in a part editor or the Notes box ends the edit and keeps the page; a second Esc goes Back (the prototype's part editor blurs on Esc; its Notes box went Back, which would lose the typing focus mid-thought). Cost if wrong: one key rule.
18. Reload saves what is pending, then reads the file again; the "⋯" menu holds Reveal in Finder and Open in Obsidian (the prototype's menu only toasts). Cost if wrong: menu items.
19. Each save registers with `VaultUndoController` as a Knowledge Base save does, so ⌘Z outside a text box undoes the last save. Cost if wrong: an undo that restores a whole save chunk; dropping it is one line.
20. The slice 2 rule "no new `SidebarItem` cases" is lifted for `.meetings` only (owner: build slice 3 as designed; the design adds the page). Cost if wrong: none beyond Decision 1.
