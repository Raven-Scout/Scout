# Daily Briefing, Slice 1: The Page Frame Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Turn the app's "Action Items" page into the "Daily Briefing" page frame from the prototype: first in
the sidebar and the page the app opens on, an in-page header that collapses on scroll, read-only earlier
days, a right rail with meetings and the digest, and one folded block for sections the contract does not
define.

**Architecture:** The page stays `ActionItemsView` and keeps its document service, writer, keyboard model
and cards. This slice changes what is around the cards: the sidebar order, the header, the page layout (one
column becomes list plus rail) and three pieces of pure logic (which days accept writes, which sections are
extra, what a meeting row and a digest hold). Each piece of logic is a small `nonisolated` type with its own
test suite; the views read from them.

**Tech Stack:** Swift 6, SwiftUI, Swift Testing (`@Test`, `#expect`), the app's design system (`DS.*` in
`apps/macos/Scout/Utilities/`).

**Spec:** `design/app-redesign/engine-work.md` (section 1, "Decided for the app") and the prototype
`design/app-redesign/prototype/index.html`. Open it with any static file server and compare each task's
result with it.

## What this slice leaves alone

These are in the prototype but belong to later slices or need engine work. Do not build them here.

- **Cards stay cards.** `TaskCardView` keeps expand-in-place, its quick actions, the keyboard model
  (`ActionItemsKeyboard.swift`) and the context menu. The item page with breadcrumb is slice 2.
- **No page stack.** `MainWindowView.selection` stays one enum. A meeting row and a digest row open their
  note through the existing `openKBNote` environment action (it switches to Knowledge Base). The full digest
  page and the meeting file page are slices 2 and 3.
- **No Meetings page** in the sidebar (slice 3) and no Questions page (board ticket).
- **No space filter, no "New today" or "Changed today" badges, no due labels, no key-facts grid.** They need
  engine work (`engine-work.md` section 3). The filter row keeps today's section and status filters.
- **No bold days in the calendar.** The existing graphical `DatePicker` popover stays.
- **No "Ask Claude" bar.**
- Everything the page has today that the prototype does not show stays as it is: the environment banner,
  preamble cards, the View menu (sort, group, density, card fields), section hints, `<details>` archive
  groups, row windowing, the bulk copy bar, toasts, undo, the loading, failed and missing-day states.

## Built on #977

`main` got a redesign pass over every page on 2026-12-09 (#977). This slice keeps it and builds on it:

- **`ListFolding`** (`ActionItems/ListFolding.swift`) decides which sections are open. Keep it. One change,
  in Task 5: To Do never folds either, like Focus and Urgent.
- **`ListFolding.hasContent`** leaves out a section with nothing to draw, which today silently drops a
  section a run added with only bullets or a table. Task 3 shows those in "Also in today's file".
- **#977 titled Control Center "Today".** Its content stays as #977 built it, but the name goes back to
  "Control Center" (David, 2026-12-09: the name should say the page is about Scout's runs, and "Today"
  collides with the Daily Briefing). It moves to the top of "Scout itself". Its "All action items" link
  stays as it is.
- Cards start closed and expand in place (`TaskCardView.startsExpanded` is false). Unchanged here.
- The date line is already only the long date (`dateline`); Week and Quarter were removed from the page
  and come back in the header's status line (Task 6).

## Global Constraints

- Work in `apps/macos/` only. No engine, plugin or contract-fixture change in this slice.
- The branch `claude/daily-briefing-slice-1` is cut from `origin/main` at `d1f451cc` (#977). Where the PR
  goes (`de-scout-next` once `main` is merged into it, or `main`) is David's call; no push and no PR from
  this plan.
- **Line numbers in this plan predate #977 and are hints only. Find each place by the symbol named.**
- Build: `xcodebuild -scheme Scout -destination 'platform=macOS' build` from `apps/macos/`.
- Test one suite: `xcodebuild -scheme Scout -destination 'platform=macOS' test -only-testing:ScoutTests/<Suite>`.
- Before the PR: `-only-testing:ScoutTests -skip-testing:ScoutTests/PageLiveUpdateTests`, then
  `-only-testing:ScoutTests/PageLiveUpdateTests`, as CI does (`.github/workflows/app-ci.yml`).
- New views use `DS.font`, `DS.Ink`, `DS.Paper`, `.editorialCard`, `DSPill`, `.dsChip`, `DSField` and the DS
  button styles. The guard suites in `ScoutTests/Utilities/` (`RawFontGuardTests`, `ButtonStyleGuardTests`,
  `CardStyleGuardTests`, `ChipStyleGuardTests`, `FieldStyleGuardTests`, `ColorMeaningGuardTests`,
  `FocusContainerGuardTests`, `ShortcutLabelGuardTests`) fail on raw fonts, system bordered buttons and
  hand-built chips or cards. Mark an icon button's hit area with `// ds-guard: hit area`.
- Keyboard shortcuts go in `Utilities/AppShortcut.swift`; keycap text comes from `ShortcutLabel`.
- `NavigationSplitView` stays the window root (`MainWindowView.swift:17-25`). No `LazyVStack` in the list
  (`ActionItemsView.swift:288`, issue #83).
- Test strings and fixtures are anonymized: Alex, Priya, Sam, `PROJ-1234`, `example-org/<repo>`. Nothing from
  a real vault.
- Use `CONTEXT.md` terms: "action item" (not task or item) in new user-facing text and doc comments, "daily
  action-items file", "workstream", "space".
- One changelog fragment: `apps/macos/changelog.d/<branch-slug>.changed.md`.
- No em-dashes in new UI text, comments or the changelog.

## Review Focus

1. **A daily action-items file with an odd Urgent heading.** A section that holds action items must always
   show in the main list, whatever its heading. Only sections without action items can move to "Also in
   today's file". Pinned in Task 3.
2. **The window is opened while the vault is not set up** (`tabsGated`). Opening on Daily Briefing must not
   bypass the gate that today shows on Control Center. Pinned in Task 1.
3. **Midnight passes while the page is open on "today".** The page must not silently become a read-only
   earlier day while the user is typing a comment; and Done on a file that is now yesterday's must be
   refused, not written. Pinned in Task 2.
4. **A narrow window.** Below the width where list and rail fit side by side, the rail's cards must still be
   reachable. Pinned in Task 5.
5. **A Meetings table with different columns**, or a digest with no "Files to Review" heading. Both cards
   must fall back to showing what is there, never an empty card. Pinned in Tasks 4 and 5.

---

### Task 1: Daily Briefing first in the sidebar and the opening page

**Files:**
- Modify: `apps/macos/Scout/Shell/MainWindowView.swift:12` (default selection), `:167-168` (case order)
- Modify: `apps/macos/Scout/Shell/GoCommands.swift:7-76` (title, shortcut keys)
- Modify: `apps/macos/Scout/Shell/SidebarView.swift:39-48` (two groups)
- Test: `apps/macos/ScoutTests/Shell/AccessibilityFoundationTests.swift:94-108`,
  `apps/macos/ScoutTests/Shell/MainWindowViewGateTests.swift`

**Interfaces:**
- Produces: `SidebarItem.allCases` in the order `actionItems, sessions, lab, knowledgeBase, controlCenter,
  health, schedules, changes`; `static let workPages: [SidebarItem]` (the first four) and
  `static let systemPages: [SidebarItem]` (the last four). The case stays named `.actionItems`; only its
  `title` changes to `"Daily Briefing"`.

- [ ] **Step 1: Change the pins in `goShortcutsFollowTheSidebar`** to the new order and add the group test.

```swift
#expect(SidebarItem.allCases.count == 8)
#expect(SidebarItem.actionItems.goShortcutKey == "1")
#expect(SidebarItem.actionItems.title == "Daily Briefing")
#expect(SidebarItem.lab.goShortcutKey == "3")
#expect(SidebarItem.knowledgeBase.goShortcutKey == "4")
#expect(SidebarItem.changes.goShortcutKey == "8")

@Test("The sidebar's two groups are every page, once, in order")
func sidebarGroupsCoverEveryPage() {
    #expect(SidebarItem.workPages + SidebarItem.systemPages == SidebarItem.allCases)
}
```

- [ ] **Step 2: Add the gate test** in `MainWindowViewGateTests`, next to the existing gated-window test:
  a window built with the default `init()` and `tabsGated == true` shows the same gate content the existing
  test expects for Control Center. Name: `gatedWindowOpeningOnDailyBriefingStillShowsTheGate`.

- [ ] **Step 3: Run both suites and see them fail.**
  `-only-testing:ScoutTests/AccessibilityFoundationTests -only-testing:ScoutTests/MainWindowViewGateTests`

- [ ] **Step 4: Implement.** `.controlCenter`'s title goes back to "Control Center", in `GoCommands.swift`
  and in the page's own header in `ControlCenterView.swift` (the word "Today" beside the date); add
  `#expect(SidebarItem.controlCenter.title == "Control Center")` to Step 1 and update any test that pins
  the title "Today". Reorder the enum cases; set each `goShortcutKey` to the page's new row number;
  title `"Daily Briefing"`; `init(initialSelection: SidebarItem = .actionItems)` and update the doc comment
  above it; in `SidebarView`, replace `Section("Scout")` with an untitled `Section` over `workPages` and
  `Section("Scout itself")` over `systemPages`. `Section("App")` with the Settings row stays. Fix the
  status-bar label for the page (`statusLabel`, `MainWindowView.swift:171-182`) if it prints the old title.

- [ ] **Step 5: Run the two suites, then `ViewSmokeTests`, `TabViewSmokeTests` and `PageLayoutTests`.** All pass.

- [ ] **Step 6: Commit.** `feat(app): Daily Briefing is the first page and the one the app opens on`

### Task 2: Earlier days are read only

**Files:**
- Create: `apps/macos/Scout/ActionItems/DayWriteRule.swift`
- Create: `apps/macos/Scout/ActionItems/Views/EarlierDayBanner.swift`
- Modify: `apps/macos/Scout/ActionItems/ActionItemsView.swift:89` (environment value), `:534`
  (`writesEnabled`), `:598-626` (`handleOp`), `:636-653` (`undoStep`), `loadedContent` (banner)
- Test: `apps/macos/ScoutTests/ActionItems/DayWriteRuleTests.swift`

**Interfaces:**
- Produces:

```swift
nonisolated enum DayWriteRule {
    /// Writes go to today's file and to later days (a snoozed action item lands there). An earlier day is
    /// read only: its action items were carried forward, so today's file is the place to change them.
    static func allowsWrites(displayed: Date, today: Date, calendar: Calendar = .current) -> Bool
}
struct EarlierDayBanner: View { let day: Date; let goToToday: () -> Void }
```

- `ActionItemsView.writesEnabled(_:)` becomes
  `static func writesEnabled(_ result: ActionItemsEnvironmentResult, displayed: Date, today: Date) -> Bool`,
  true only when `result.ok` and `DayWriteRule.allowsWrites`. Every call site passes `displayedDate` and
  `Self.today()` read at call time, not captured.

- [ ] **Step 1: Write `DayWriteRuleTests`.**

```swift
@Test func todayAllowsWrites()      // displayed == today at 00:00 and at 23:59 -> true
@Test func yesterdayIsReadOnly()    // today minus 1 day -> false
@Test func tomorrowAllowsWrites()   // today plus 1 day -> true
@Test func midnightTurnsTheOpenDayReadOnly()
// displayed = 8 Dec; today = 8 Dec 23:59 -> true; today = 9 Dec 00:01 -> false
```

- [ ] **Step 2: Run it, see it fail** (`DayWriteRule` not defined).

- [ ] **Step 3: Implement `DayWriteRule` and the new `writesEnabled`.** Compare start-of-day values. In
  `handleOp`, the existing guard throws `ActionItemsWritesOffError()` when the rule says no, so a Done that
  arrives after midnight is refused before `writer.submit`. Pass the same rule into the `undoStep` closure.

- [ ] **Step 4: Add `EarlierDayBanner`** above the dateline in `loadedContent` when the day is before today.
  Text: "You are looking at {weekday, day month}, as the file stood at the end of that day. Action items can
  be changed only on today." with a "Go to today" button that sets `displayedDate = Self.today()`. Use
  `DSBanner` styling.

- [ ] **Step 5: Add a render test** to `ViewSmokeTests` (follow its existing pattern for this page): the page
  on a past date contains the banner text and no enabled Done button. Name:
  `earlierDayShowsBannerAndNoWriteControls`.

- [ ] **Step 6: Run `DayWriteRuleTests`, `ViewSmokeTests`, `ActionItemsWriterTests`, `WriteSafetyTests`.** Pass.

- [ ] **Step 7: Commit.** `feat(app): an earlier day's action items are read only`

### Task 3: "Also in today's file" for sections the contract does not define

**Files:**
- Create: `apps/macos/Scout/ActionItems/ExtraSections.swift`
- Create: `apps/macos/Scout/ActionItems/Views/ExtraSectionsView.swift`
- Modify: `apps/macos/Scout/ActionItems/ActionItemsParser.swift:1014-1028` (`kindFor`)
- Modify: `apps/macos/Scout/ActionItems/ActionItemsView.swift` (`loadedContent`, around `:865`)
- Test: `apps/macos/ScoutTests/ActionItems/ExtraSectionsTests.swift`,
  `apps/macos/ScoutTests/ActionItems/ActionItemsParserTests.swift`

**Interfaces:**
- Produces:

```swift
nonisolated enum ExtraSections {
    /// Titles of the contract's sections that parse as `.neutral` and still belong in the main list.
    static let standardNeutralTitles = ["parked", "run notes"]
    /// Splits a day's sections: `extra` are `.neutral` sections with no action items, no archive group and
    /// a title outside the contract; everything else stays in `main`, in file order.
    static func split(_ sections: [ActionSection]) -> (main: [ActionSection], extra: [ActionSection])
}
struct ExtraSectionsView: View { let sections: [ActionSection] }
```

- [ ] **Step 1: Write the parser test** in `ActionItemsParserTests`:

```swift
@Test("A 🎯 heading that is not Today's Focus is not a focus section")
func reusedFocusEmojiIsNeutral() {
    #expect(ActionItemsParser.kindFor(emoji: "🎯", title: "Since the last run (newest window first)") == .neutral)
    #expect(ActionItemsParser.kindFor(emoji: "🎯", title: "Today's Focus") == .focus)
    #expect(ActionItemsParser.kindFor(emoji: "💡", title: "Today's Focus (continuity from yesterday)") == .focus)
}
```

- [ ] **Step 2: Write `ExtraSectionsTests`.** Build sections with the suite's existing helpers.

```swift
@Test func neutralSectionWithoutActionItemsIsExtra()
// "Vendor follow-ups", bullets only -> extra
@Test func sectionWithActionItemsStaysInMainWhateverItsHeading()
// "🚨 Do now", one open action item -> main (Review Focus 1)
@Test func parkedAndRunNotesStayInMain()
// "🅿️ Parked", "🪵 Run notes & connector availability" -> main
@Test func sectionWithArchiveGroupStaysInMain()
@Test func knownKindsAreNeverExtra()   // urgent, todo, watching, personal, focus, meetings, done, digest
@Test func orderIsFileOrder()
```

- [ ] **Step 3: Run both suites, see them fail.**

- [ ] **Step 4: Implement.** In `kindFor`, `"💡", "🎯"` return `.focus` only when the lowercased title
  contains `"focus"`, else fall through to the personal check and `.neutral`. `ExtraSections.split` as
  documented; a standard neutral title matches when the lowercased title contains it.

- [ ] **Step 5: Run `ParserContractTests`.** It must pass unchanged; the shared corpus does not pin section
  kinds. If it fails, stop and report: the corpus is a contract file and is not edited in this slice.

- [ ] **Step 6: Build `ExtraSectionsView`.** One `DisclosureGroup`, folded by default, label "Also in
  today's file" with the count ("2 sections") and the hint "added by runs, outside the standard sections".
  Open, each section shows its title, its `bullets` as plain lines and its `tables` through
  `MeetingsTableView(tables:)`. No checkboxes, no actions. Render nothing when `sections` is empty. In
  `loadedContent`, split the arranged sections before `ListFolding.drawn(...)`: `main` goes through `drawn`
  and the `ForEach` as today, and `ExtraSectionsView(sections: extra)` comes after the last section. Hide
  the block while a search is active.

- [ ] **Step 7: Add a render test** to `ViewSmokeTests`: a document with one extra section shows "Also in
  today's file" and "1 section". Name: `extraSectionShowsInTheFoldedBlock`.

- [ ] **Step 8: Run `ExtraSectionsTests`, `ActionItemsParserTests`, `ActionItemsLayoutTests`,
  `ActionItemsArrangementTests`, `ViewSmokeTests`.** Pass.

- [ ] **Step 9: Commit.** `feat(app): sections outside the contract go into one folded block`

Note for the PR description: the engine's own renderer (`plugin/engine/scout/action_items/render.py`) still
maps 🎯 to Today's Focus. That is left alone here and is part of the engine ticket for sections a run adds.

### Task 4: Typed meeting rows and digest content

**Files:**
- Create: `apps/macos/Scout/ActionItems/Models/MeetingRow.swift`
- Create: `apps/macos/Scout/ActionItems/Models/DigestContent.swift`
- Modify: `apps/macos/Scout/ActionItems/Models/ActionSection.swift`,
  `apps/macos/Scout/ActionItems/ActionItemsParser.swift:575` (the `### ` branch)
- Test: `apps/macos/ScoutTests/ActionItems/MeetingRowTests.swift`,
  `apps/macos/ScoutTests/ActionItems/DigestContentTests.swift`

**Interfaces:**
- Produces:

```swift
// ActionSection gains, beside `bullets` and `subheads`:
struct BulletGroup: Equatable, Hashable, Sendable { let subhead: String?; let bullets: [String] }
let bulletGroups: [BulletGroup]   // bullets in file order, grouped under the `### ` heading above them

nonisolated struct MeetingRow: Equatable, Sendable, Identifiable {
    let id: Int                // row index
    let time: String
    let name: String
    let prepNote: String?      // wikilink target of the Prep cell, e.g. "platform-standup/2026-12-08"
    let status: String
    /// Rows of a table whose headers are Time | Meeting | Prep | Status (any case). Nil for any other table.
    static func rows(from table: ActionSection.Table) -> [MeetingRow]?
}

nonisolated struct DigestContent: Equatable, Sendable {
    struct FileLine: Equatable, Sendable, Identifiable {
        let id: Int; let note: String?; let name: String; let reason: String
    }
    let summary: String?        // the paragraph before the first `### `, Markdown emphasis kept
    let files: [FileLine]       // bullets under "Files to Review"
    let growth: [String]        // bullets under a heading that starts with "KB Growth"
    let other: [String]         // every bullet under no heading or another heading
    init(section: ActionSection)
}
```

- [ ] **Step 1: Write `MeetingRowTests`.**

```swift
@Test func parsesTheContractTable()
// headers ["Time","Meeting","Prep","Status"], row ["09:30","Platform standup","[[platform-standup/2026-12-08|prep]]","upcoming"]
// -> time "09:30", name "Platform standup", prepNote "platform-standup/2026-12-08", status "upcoming"
@Test func emptyPrepCellMeansNoPrepNote()        // "" and "—" -> nil
@Test func headersMatchWhateverTheirCase()
@Test func anotherTableShapeIsNotMeetings()      // ["Time","Meeting"] -> nil (Review Focus 5)
@Test func shortRowIsSkippedNotCrashed()
```

  First check, in the suite, what the parser leaves in a table cell: parse a two-line Meetings table through
  `ActionItemsParser` and assert the Prep cell still holds `[[...|prep]]`. If the parser strips wikilinks from
  cells, `rows(from:)` cannot recover the target: stop and report before going on.

- [ ] **Step 2: Write `DigestContentTests`** from the contract's format
  (`plugin/phases/core/action-items.md`, "Scout Digest").

```swift
@Test func splitsFilesGrowthAndSummary()
// "**Scout ran 3 sessions today** (briefing, dreaming). Here's what needs your attention:"
// "### Files to Review" / "- **[[auth/platform-auth]]** — PROJ-1234 moved to review"
// "### KB Growth Today" / "- 116 entities"
// -> summary set, files[0].note == "auth/platform-auth", files[0].name == "platform-auth",
//    files[0].reason == "PROJ-1234 moved to review", growth == ["116 entities"]
@Test func fileLineWithoutWikilinkKeepsItsText()   // note nil, name = text before the separator
@Test func digestWithoutHeadingsPutsEveryBulletInOther()   // Review Focus 5
@Test func inputNeededTableIsIgnored()             // tables are not part of DigestContent
@Test func separatorCanBeEmDashEnDashOrHyphen()
```

- [ ] **Step 3: Run both, see them fail.**

- [ ] **Step 4: Implement.** In the parser, the `### ` branch already records `subheads`; also start a new
  `BulletGroup` there and append each section bullet to the current group. Keep `bullets` as it is (other
  views read it). If the parser does not keep the digest's lead paragraph anywhere, add
  `let lead: String?` to `ActionSection` for the non-bullet text before the first `### ` and fill it for
  every section. `stableID` inputs stay unchanged.

- [ ] **Step 5: Run the two suites plus `ActionItemsParserTests`, `ParserContractTests`,
  `CollapsedDetailsTests`, `PerfHarnessTests`.** Pass.

- [ ] **Step 6: Commit.** `feat(app): typed meeting rows and digest content from the daily action-items file`

### Task 5: List and rail side by side

**Files:**
- Create: `apps/macos/Scout/ActionItems/Views/BriefingRail.swift` (holds `MeetingsCard`, `DigestCard`)
- Create: `apps/macos/Scout/ActionItems/BriefingLayout.swift`
- Modify: `apps/macos/Scout/ActionItems/ActionItemsView.swift:286-318` (`scrollingList`), `loadedContent`
- Modify: `apps/macos/Scout/ActionItems/ListFolding.swift` (`neverFolds`: add `.todo`),
  `apps/macos/Scout/ActionItems/Views/FilterChipsView.swift` (drop the Meetings and Digest chips)
- Test: `apps/macos/ScoutTests/ActionItems/BriefingLayoutTests.swift`,
  `apps/macos/ScoutTests/Shell/PageLayoutTests.swift`

**Interfaces:**
- Consumes: `MeetingRow.rows(from:)`, `DigestContent(section:)` from Task 4; `ExtraSections.split` from Task 3.
- Produces:

```swift
nonisolated enum BriefingLayout {
    static let railWidth: CGFloat = 340
    static let minListWidth: CGFloat = 560
    /// The rail sits beside the list when both fit; otherwise its cards go below the list.
    static func railBeside(pageWidth: CGFloat) -> Bool      // pageWidth >= minListWidth + railWidth
    /// The sections the rail takes out of the list: today's meetings and the digest.
    static func railSections(_ sections: [ActionSection]) -> (meetings: ActionSection?, digest: ActionSection?)
}
struct BriefingRail: View {
    let meetings: ActionSection?
    let digest: ActionSection?
    let openNote: (String) -> Void
}
```

- [ ] **Step 1: Write `BriefingLayoutTests`.**

```swift
// in ListFoldingTests:
@Test func toDoNeverFolds()                // a .todo section: neverFolds true, isOpen true with no clicks
// in BriefingLayoutTests:
@Test func railSitsBesideAWideList()       // 900 -> true
@Test func railGoesBelowANarrowList()      // 899 -> false (Review Focus 4)
@Test func railTakesTheFirstMeetingsAndDigestSections()
@Test func aDayWithoutMeetingsOrDigestHasNoRailSections()   // both nil
```

- [ ] **Step 2: Run, see it fail.**

- [ ] **Step 3: Implement `BriefingLayout`** and add `.todo` to `ListFolding.neverFolds`. Update the
  `ListFoldingTests` cases that expect To Do folded.

- [ ] **Step 4: Build the cards.**
  - `MeetingsCard`: title "Meetings today" (or "Meetings on {d MMM}" on another day) and the count. For
    each `MeetingRow`: time in mono, name, then "Prep" as a link when `prepNote != nil`, else "No prep file",
    then the status. A row with a prep note calls `openNote(prepNote)`. When `MeetingRow.rows(from:)` is nil
    for a table, draw that table with `MeetingsTableView` inside the card.
  - `DigestCard`: title "What Scout did" and the digest's time from the section title. The summary; "Needs
    your attention" over the first three `files` (name as a link calling `openNote(note)`, reason below,
    two lines); a "Show all (n)" toggle that reveals the remaining files and the `growth` lines in place.
    When `files` is empty, show `other` as plain lines. Never an empty card: with no content at all the card
    is not drawn.
  - Both use `.editorialCard`.

- [ ] **Step 5: Lay the page out.** Wrap `scrollingList` in a `GeometryReader`-free split: an `HStack` of the
  existing list `ScrollView` and, when `BriefingLayout.railBeside(pageWidth:)`, a second `ScrollView` of
  `BriefingRail` at `railWidth`, separated by a vertical `EditorialRule`. Read the page width with
  `onGeometryChange`. The list keeps `maxWidth: 1040`. The meetings and digest sections never go through `SectionView` any more: filter them out of the arranged
  sections before `ListFolding.drawn(...)`, in both layouts. When the rail is beside the list it holds the
  two cards; when it is not, `BriefingRail` is appended after the last list section (before "Also in today's
  file"), so nothing is lost in a narrow window. The cards are always open; they do not fold. If
  `FilterChipsView` offers section chips for Meetings and Digest, remove those two: they no longer filter
  anything. Remove `.scrollIndicators(.visible)` from the list (`:317`) and set
  neither scroll view's indicators, so both use the system's overlay bars. Wire `openNote` to the
  `openKBNote` environment action.

- [ ] **Step 6: Extend `PageLayoutTests`** (follow its pattern for this page) with two cases: at 1280 wide
  the hosted page contains "Meetings today" outside the list scroll view; at 800 wide it contains "Meetings
  today" inside it. Names: `railBesideTheListAtFullWidth`, `railBelowTheListWhenNarrow`.

- [ ] **Step 7: Run `BriefingLayoutTests`, `PageLayoutTests`, `ViewSmokeTests`, `ActionItemsLayoutTests`,
  `FocusContainerWindowTests`, then `PageLiveUpdateTests` alone.** Pass. Scroll a long day by hand in a
  Debug build and confirm the CPU settles (issue #83's symptom is a pinned main thread).

- [ ] **Step 8: Commit.** `feat(app): meetings and the digest in a rail beside the action items`

### Task 6: The in-page header

**Files:**
- Create: `apps/macos/Scout/ActionItems/Views/BriefingHeader.swift`
- Create: `apps/macos/Scout/ActionItems/BriefingHeaderModel.swift`
- Modify: `apps/macos/Scout/ActionItems/ActionItemsView.swift:15` (default filter), `:52-116` (filter strip,
  `.searchable`, `.toolbar`), `:422-443` (`dateline`), `:575-588` (`longDate`, `weekLabel`)
- Modify: `apps/macos/Scout/ActionItems/Views/DatePickerToolbarItem.swift` (rename to `DayNavigator`, same
  behaviour), `apps/macos/Scout/ActionItems/ActionItemsViewMode.swift:20` ("Topics" becomes "Workstreams")
- Test: `apps/macos/ScoutTests/ActionItems/BriefingHeaderModelTests.swift`

**Interfaces:**
- Produces:

```swift
nonisolated enum BriefingHeaderModel {
    static let collapseAfter: CGFloat = 70      // list scrolled further than this: collapse
    static let expandBefore: CGFloat = 8        // list scrolled back above this: expand
    static func isCollapsed(was: Bool, offset: CGFloat) -> Bool
    /// "Tuesday, December 8"
    static func dayTitle(_ day: Date, calendar: Calendar, locale: Locale) -> String
    /// "Today · Week 50 · Q4 · updated 07:30" / "Earlier day · Week 50 · Q4 · updated 19:06"
    static func statusLine(day: Date, today: Date, fileModified: Date?, calendar: Calendar, locale: Locale) -> String
    /// Names of the filters that are not at their default, for the chip in the collapsed header.
    static func activeFilters(_ filter: ActionItemsFilter, view: ActionItemsViewMode) -> [String]
}
struct BriefingHeader: View   // title, day, status line, search, DayNavigator, more menu; collapsed: Bool
```

- [ ] **Step 1: Write `BriefingHeaderModelTests`.**

```swift
@Test func collapsesPastTheThresholdAndStaysCollapsed()
// was false: 70 -> false, 71 -> true; was true: 30 -> true, 8 -> true, 7 -> false
@Test func dayTitleIsWeekdayMonthDay()            // 2026-12-08, en_US -> "Tuesday, December 8"
@Test func statusLineForToday()                   // -> "Today · Week 50 · Q4 · updated 07:30"
@Test func statusLineForAnEarlierDay()            // starts with "Earlier day"
@Test func statusLineWithoutAFileDropsTheUpdatedPart()
@Test func defaultFiltersNameNothing()            // status .open, no kinds, list -> []
@Test func nonDefaultFiltersAreNamed()            // status .snoozed, board -> ["Snoozed", "Board"]
```

- [ ] **Step 2: Run, see it fail.**

- [ ] **Step 3: Implement `BriefingHeaderModel`.** Move `longDate`'s formatting into it and delete the
  private copy. Week is the ISO week of the day; quarter is `(month - 1) / 3 + 1`.

- [ ] **Step 4: Build `BriefingHeader` and put it above the filter strip.**
  - Expanded: "Daily Briefing" and the day title on one line (`.display` serif, the day in `DS.Ink.p2` after
    a thin vertical rule), the status line below (`.label`), and on the right a `DSField` search bound to
    `filter.searchText` with the prompt "Search tasks, tickets, people", the `DayNavigator`, and a "More"
    menu (`ellipsis`) with "Select action items to copy" (calls `toggleSelectionMode()`, List view only),
    "Reveal in Finder" (the existing action) and "Open in Knowledge Base" (calls `openKBNote` with the day
    file's vault-relative path).
  - Collapsed: one row; the title and day in `.headline` serif, no status line, the same controls, and a
    chip with `activeFilters(...)` joined by " · " when it is not empty. Clicking the chip scrolls the list
    to the top.
  - Remove `.searchable`, `.searchFocused` wiring to the toolbar, the `.toolbar { ... }` block, the "Select"
    button in the filter strip, and the `dateline` view with its hardcoded "repo ~/Scout". Keep ⌘F: the
    hidden Find button now focuses the header's field.
  - The filter strip (filters, view switch, View menu) hides while `collapsed`.

- [ ] **Step 5: Drive `collapsed` from the list's scroll offset** with `onScrollGeometryChange` on the list
  `ScrollView`, through `BriefingHeaderModel.isCollapsed(was:offset:)`. Animate with the app's `Motion`
  helper so it respects Reduce Motion.

- [ ] **Step 6: Change the default filter** at `ActionItemsView.swift:15` to `status: .open`, and the
  `.topics` display name to "Workstreams". Search the tests for the string "Topics" and the `.all` default
  and update the ones that pin them.

- [ ] **Step 7: Run `BriefingHeaderModelTests`, `ViewSmokeTests`, `PageLayoutTests`,
  `AccessibilityFoundationTests`, `ShortcutLabelGuardTests`, `FieldStyleGuardTests`,
  `FocusContainerWindowTests`.** Pass. In a Debug build check: ⌘F focuses the field, the header collapses
  and expands once per scroll without flicker at the threshold, and the window's title bar no longer
  overlaps any control.

- [ ] **Step 8: Commit.** `feat(app): the Daily Briefing's own header, collapsing on scroll`

### Task 7: Changelog, full run, compare with the prototype

**Files:**
- Create: `apps/macos/changelog.d/<branch-slug>.changed.md`

- [ ] **Step 1: Write the fragment** (bullets only, no heading):

```markdown
- **Action Items is now Daily Briefing**, the first page in the sidebar and the one the app opens on. The
  sidebar has two groups: your work, and "Scout itself".
- The page has its own header with the day, search and day navigation; it folds to one row when you scroll.
  The window's toolbar no longer overlaps the title.
- Today's meetings and the Scout Digest sit in a rail beside the action items (below them in a narrow
  window). The digest now shows its "Files to Review" lines.
- An earlier day is read only; action items are changed on today.
- Sections a run added outside the standard ones are gathered in one folded block, "Also in today's file".
- To Do is open when the page opens, like Focus and Urgent.
- The page about Scout's runs is called Control Center again.
- The list opens on open action items. "Topics" is now "Workstreams".
```

- [ ] **Step 2: Run the whole suite as CI does** (the two commands in Global Constraints) and
  `apps/macos/scripts/check-coverage.sh`. All pass.

- [ ] **Step 3: Compare with the prototype** in a Debug build ("Scout Dev") against a vault, read only:
  sidebar order, header expanded and collapsed, rail beside and below, an earlier day, a day with no file,
  the folded block. List every difference in the PR description; do not fix the ones this plan leaves alone.

- [ ] **Step 4: Commit.** `docs(app): changelog for the Daily Briefing page frame`
