# Daily Briefing, Slice 2: Pages for an Action Item, a Note and the Digest Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** An action item, a linked note and the full Scout Digest open as full pages inside the Daily Briefing,
with a breadcrumb and Back; action items in the List become rows that open their page.

**Architecture:** `ActionItemsView` gets a small page stack of its own (`BriefingStack` of `BriefingRoute`
values) and draws the top page in a `ZStack` over the list, which stays mounted, hidden and disabled underneath,
so the day, filters, folding, row windows, scroll position and cursor survive Back. We do not use
`NavigationStack`: the window root must stay the `NavigationSplitView` (`MainWindowView.swift`, issue #9), the
app sets no toolbar and no `.navigationTitle` (one renamed the window, see `RunDetailView.swift`), each page draws
its own header, and a pushed `NavigationStack` destination would bring a system back button and its own toolbar
and focus handling that the breadcrumb, the Esc key and `dsFocusContainer` would then have to fight. An action
item on the stack is an `ActionItemKey` (tag first, ADR 0009; subject and place for an untagged line), resolved
against the current document on every reparse. Writes move out of the view into one `ActionItemWrites` object
that rows, the item page and the Board call.

**Tech Stack:** Swift 6, SwiftUI, Swift Testing (`@Test`, `#expect`), the app's design system (`DS.*` in
`apps/macos/Scout/Utilities/`), `KBReaderWebView` for the note page, `MarkdownBodyView` for the context note.

**Spec:** `design/app-redesign/engine-work.md` (sections 1, 3, 5, 7) and the prototype
`design/app-redesign/prototype/index.html` (`rowHtml`, `crumbs`, `openItem`, `openDigest`, `openMeeting` for the
note page). The survey this plan was written from is `.superpowers/sdd/slice-2-code-map.md`; it is a map, so
check each place against the source.

## What this slice leaves alone

- **The key-facts grid, the dated "What Scout found" timeline and "Carried detail" as a structured fold.** The
  context note is rendered as the Markdown it is (engine-work.md section 3, "A context note with a fixed shape").
- **The space chip and the space filter**, due labels, "New today" and "Changed today". No data in the app.
- **"Done with comment" as one write, and Unsnooze.** No engine command for either (engine-work.md "Smaller
  gaps"). The item page offers Done and, beside it on the same page, the comment composer: two writes, as today.
  A snoozed action item offers Done and Snooze (to change the date); ⌘Z right after a snooze undoes it, as today.
- **The Meetings page and the meeting file page** with Prep, Notes and Synthesis and their editing (slice 3). In
  this slice a rail meeting row with a Prep link opens that prep note on the stack as a read-only note page
  (Task 10).
- **The Ask Claude bar, Questions, editing notes** (the note page is read only), **URL deep links.**
- **Workstreams** rows keep expanding in place (`StepRowView`, `StepDetailView`).
- **Sub-items** (`indentLevel > 0`) stay the indented lines they are today, with no page of their own.
- Any engine, plugin or contract-fixture change.

## Global Constraints

- Work in `apps/macos/` only. No engine, plugin or contract-fixture change.
- Branch `claude/daily-briefing-slice-1`, now based on `de-scout-next` with `main` merged (PR
  Raven-Scout/Scout#1000) plus the undo of #988's Action Items page. Further updates on `main` are ignored for
  now (owner, 2026-12-10). No push, no PR from this plan.
- **Line numbers are hints only. Find each place by the symbol named.**
- Never touch the vault (`~/Scout`). Tests use temp vaults (`SmokeVault`) and anonymized text: Alex, Priya, Sam,
  `PROJ-1234`, `example-org/<repo>`, invented tags (`XI7391`, `IOTA`, `NTX`, `BBBB`).
- No AI attribution in commits or files. No em-dashes in new UI text, comments, tests or the changelog.
- Build: `xcodebuild -scheme Scout -destination 'platform=macOS' build` from `apps/macos/`.
- Test one suite: `xcodebuild -scheme Scout -destination 'platform=macOS' test -only-testing:ScoutTests/<Suite>`.
- Full run as CI: `-only-testing:ScoutTests -skip-testing:ScoutTests/PageLiveUpdateTests`, then
  `-only-testing:ScoutTests/PageLiveUpdateTests` (`.github/workflows/app-ci.yml`).
- New files land in the target by themselves (the project uses synchronized folders).
- Design-system styles only: `DS.font`, `DS.Ink`, `DS.Paper`, `.editorialCard`, `DSPill`, `.dsChip`, `DSField`,
  the DS button styles, `.plainHit`. The guard suites in `ScoutTests/Utilities/` (`RawFontGuardTests`,
  `ButtonStyleGuardTests`, `CardStyleGuardTests`, `ChipStyleGuardTests`, `FieldStyleGuardTests`,
  `ColorMeaningGuardTests`, `FocusContainerGuardTests`, `ShortcutLabelGuardTests`) must pass. A focusable
  container uses `dsFocusContainer` and rings something with `dsCursorRing` (never `.focusable(`). Keyboard
  shortcuts go in `AppShortcut`; keycap text comes from `ShortcutLabel`. Do not bind ⌘[ (the Lab's step back).
- `NavigationSplitView` stays the window root. No `LazyVStack` in the list (#83). Nothing scroll-driven writes
  observed state (#83, #88): a row's hover is that row's own `@State`, and quick actions fade by opacity so the
  list never relays out on hover. Keep `TaskWindow`.
- No new `SidebarItem` cases: `AccessibilityFoundationTests` pins 8 pages and ⌘1 to ⌘8.
- `CONTEXT.md` words: "action item" (never "task" or a bare "item" in user-facing text), "context note", "tag",
  "workstream", "daily action-items file", "digest". The linked-notes block is "Linked notes", never "Sources".
- Tests inject locale (`en_US_POSIX` or `en_US`), calendar (Gregorian) and time zone (`UTC` or `Europe/Prague`)
  wherever a date is formatted or compared.
- Changelog fragments: `apps/macos/changelog.d/daily-briefing-slice-2.changed.md` and
  `daily-briefing-slice-2.removed.md` (bullets only, format in `plugin/changelog.d/README.md`).

## Review Focus

1. **A run rewrites the day file while an item page is open** (a line added above, the item moved to Done, two
   untagged lines with the same subject). The page must keep showing the same action item, never its neighbour,
   and say so when it is gone. Pinned in Task 3 (`ActionItemKeyTests`).
2. **Midnight passes while the item page is open on today.** Done pressed at 00:01 must be refused, not written
   to yesterday's file, and the bar must turn read only. Pinned in Task 2
   (`midnightTurnsAnOpenPageReadOnly`) and Task 5 (`theBarFollowsTheClock`).
3. **Typing on the item page.** A "d", "s" or "r" typed into the comment box or the agent prompt must be text,
   not Done, Snooze or Reopen; Esc in the comment box cancels the box, not the page. Pinned in Task 5
   (`ActionItemPageKeysTests`, `lettersInTheCommentBoxAreText`).
4. **The list underneath a page.** Tab and VoiceOver must not reach the hidden list, and Back must give the keys
   back to the list with the cursor on the row the page showed. Pinned in Task 3
   (`aPageHidesTheListFromVoiceOver`, `tabOnAPageNeverReachesTheList`, `backPutsTheCursorOnTheRow`).
5. **A linked note that does not resolve**, or a knowledge base that is still loading or missing. The note page
   must wait, then fall back to "Open in Obsidian", never show an empty page. Pinned in Task 6
   (`anUnknownNoteFallsBackToObsidian`, `aVaultWithoutAKnowledgeBaseFallsBack`).

---

### Task 1: Follow-ups from the previous review

Model tier: mechanical.

Reconsidered against rows (Task 7): the "Tell Claude what to do about this" button becomes the row's "Start an
agent session" quick action, so its render test is written once, against the row, in Task 7; the suite whose
name has the em-dash moves to the row in Task 8 and is renamed there. What is left here is what does not depend
on rows.

**Files:**
- Modify: `apps/macos/Scout/ActionItems/TopicBoard/PromptBox.swift` (`.padding(.leading, 20)`)
- Modify: `apps/macos/ScoutTests/ActionItems/TaskCardAskClaudeTests.swift` (`@Suite` name only)
- Modify: `apps/macos/changelog.d/daily-briefing-slice-1.changed.md` (branch-only fragment, main does not have it)
- Test: `apps/macos/ScoutTests/Shell/ComponentSmokeTests.swift`

**Interfaces:**
- Produces: `PromptBox(context:session:scoutDirectory:isOpen:leadingInset:)` with
  `var leadingInset: CGFloat = 20`. Workstreams callers (`StepRowView`, `TopicSectionView`) keep the default.

- [ ] **Step 1: Write the render test** in `ComponentSmokeTests`:

```swift
@Test("the prompt box renders at the default and a row's inset")
func promptBoxInsets() async {
    for inset: CGFloat in [20, 14] {
        let nodes = await AccessibilityTree.nodes(of: PromptBox(
            context: { "ctx" }, session: nil, scoutDirectory: URL(fileURLWithPath: "/tmp"),
            isOpen: .constant(true), leadingInset: inset))
        #expect(nodes.contains { $0.label == "Send" })
    }
}
```

- [ ] **Step 2: Run it, see it fail** (extra argument `leadingInset`).
- [ ] **Step 3: Add `leadingInset`** and use it for `.padding(.leading, ...)`. Pass `leadingInset: 14` from
  `TaskCardView`'s `PromptBox` (the card is gone in Task 8; the row passes its own inset in Task 7).
- [ ] **Step 4: Rename the suite** to `"Action Items card: tell Claude"` (a colon where the dash was).
- [ ] **Step 5: Fix the fragment sentence.** In `daily-briefing-slice-1.changed.md` replace "stays on the closed
  card of every item not yet done" with "stays on every open top-level action item in the List".
- [ ] **Step 6: Run `ComponentSmokeTests`, `TaskCardAskClaudeTests`.** Pass.
- [ ] **Step 7: Commit.** `fix(app): PromptBox takes its leading inset; review follow-ups`

### Task 2: Writes move out of the page view

Model tier: integration. No behaviour change; every existing test passes unchanged.

**Files:**
- Create: `apps/macos/Scout/ActionItems/ActionItemWrites.swift`
- Modify: `apps/macos/Scout/ActionItems/ActionItemsView.swift` (`handleOp`, `setToast`, `toast`, `toastTask`,
  every `onOp: handleOp`, `openDayFileInObsidian`, `revealTagged`'s toast, the toast overlay)
- Test: `apps/macos/ScoutTests/ActionItems/ActionItemWritesTests.swift`

**Interfaces:**
- Produces:

```swift
@MainActor @Observable
final class ActionItemWrites {
    struct Context {
        let writer: ActionItemsWriter
        let documents: ActionItemsDocumentService
        let environment: ActionItemsEnvironmentState   // `.result` read at call time
        let vaultUndo: VaultUndoController
        let undoManager: UndoManager?
        let displayedDate: () -> Date
        let reopened: (_ subject: String, _ tag: String?) -> Void
    }
    init(today: @escaping () -> Date = { ActionItemsDay.today() })
    var context: Context?
    private(set) var toast: String?
    /// `ActionItemsView.writesEnabled` with the current check and `today()`, read now.
    func writesEnabled(displayed: Date) -> Bool
    /// What `ActionItemsView.handleOp` did, unchanged. Throws `ActionItemsWritesOffError()` with no context.
    func submit(_ op: WriteOp, lineNumber: Int?) async throws
    /// Shows `text` for 4 s; a newer toast cancels the older one's timer.
    func showToast(_ text: String)
}
```

- `ActionItemsView.writesEnabled`, `refusal` and `undoStep` stay where they are (tests pin them);
  `ActionItemWrites` calls them.

- [ ] **Step 1: Write `ActionItemWritesTests`.** Build the writer with `RecordingRunner`
  (`ActionItemsWriterTests.swift`), the documents and `vaultUndo` from a `SmokeVault`, and an
  `ActionItemsEnvironmentState`. Dates in `TimeZone(identifier: "Europe/Prague")`.

```swift
@Test func anEarlierDayIsRefusedBeforeTheWriter()
// displayed 2026-12-08, today 2026-12-09 -> throws ActionItemsWritesOffError(reason: .earlierDay);
// await recorder.calls.isEmpty
@Test func aFailedEngineCheckIsRefusedAsEngine()
// environment.result = .init(ok: false, message: "x") -> throws ActionItemsWritesOffError(reason: .engine)
@Test func midnightTurnsAnOpenPageReadOnly()
// displayed 2026-12-08; today() returns 12-08 23:59 for the first submit, 12-09 00:01 for the second:
// first .markDone(subject: "Reply to Priya", shortPrefix: "XI7391") runs (1 call), second throws .earlierDay
// (still 1 call)  (Review Focus 2)
@Test func aDoneRegistersItsUndo()
// UndoManager(); after markDone with tag "XI7391": undoManager.canUndo == true
@Test func noContextRefusesTheWrite()
@Test func aNewerToastReplacesTheOlder()
// showToast("a"); showToast("b"); toast == "b"
```

- [ ] **Step 2: Run, see it fail** (`ActionItemWrites` not defined).
- [ ] **Step 3: Implement `ActionItemWrites`** by moving the bodies of `handleOp` and `setToast`. The
  environment-failure toast text stays "Couldn't save: Scout's engine isn't working. See Settings ▸ Engine."
- [ ] **Step 4: Wire `ActionItemsView`.** `@State private var writes = ActionItemWrites()`; set
  `writes.context` in `.onAppear` and again in `.onChange(of: undoManager)`, with `displayedDate: { displayedDate }`
  and `reopened: revealReopened`. Every `onOp: handleOp` becomes `onOp: writes.submit`; every `setToast` becomes
  `writes.showToast`. The toast overlay reads `writes.toast` and animates with
  `.animation(reduceMotion ? nil : .easeOut(duration: 0.18), value: writes.toast)`. Delete `handleOp`,
  `setToast`, `toast`, `toastTask`.
- [ ] **Step 5: Run `ActionItemWritesTests`, `DayWriteRuleTests`, `TabViewSmokeTests`, `ViewSmokeTests`,
  `ActionItemsWriterTests`, `VaultWritePathTests`, `PerfHarnessTests`.** Pass, the existing ones unchanged.
- [ ] **Step 6: Commit.** `refactor(app): action item writes live in one object the pages share`

### Task 3: The page stack

Model tier: design judgment.

**Files:**
- Create: `apps/macos/Scout/ActionItems/BriefingStack.swift` (`BriefingRoute`, `BriefingStack`, `BriefingBreadcrumb`)
- Create: `apps/macos/Scout/ActionItems/ActionItemKey.swift` (`ActionItemKey`, `BriefingPager`)
- Create: `apps/macos/Scout/ActionItems/Views/BriefingPageFrame.swift`
- Modify: `apps/macos/Scout/ActionItems/ActionItemsView.swift` (`init`, `body`, `listContent`, the ⌘F button)
- Modify: `apps/macos/Scout/Shell/MainWindowView.swift` (`.actionItems` case, the `requestedSidebar` handlers)
- Test: `apps/macos/ScoutTests/ActionItems/BriefingStackTests.swift`,
  `apps/macos/ScoutTests/ActionItems/ActionItemKeyTests.swift`,
  `apps/macos/ScoutTests/Shell/BriefingPageRenderTests.swift`,
  `apps/macos/ScoutTests/Utilities/FocusContainerWindowTests+Pages.swift`,
  `apps/macos/ScoutTests/Shell/MainWindowViewGateTests.swift`

**Interfaces:**
- Produces:

```swift
nonisolated struct ActionItemKey: Hashable, Sendable {
    let tag: String?        // the [#TAG], compared case-insensitively
    let subject: String     // ActionTask.matchableSubject
    let place: Int          // among untagged top-level lines with this subject, in file order
    init(_ task: ActionTask, in sections: [ActionSection])
    /// Every task of the day: each section's tasks and its archive groups' (`collapsed`) tasks, Done included.
    /// Tag first; an untagged key by subject and place, as `ActionItemsKeyboardContext.reconcile` does.
    func find(in sections: [ActionSection]) -> (task: ActionTask, section: ActionSection)?
}
nonisolated enum BriefingPager {
    struct Position: Equatable { let index: Int; let count: Int; let previous: UUID?; let next: UUID? }
    /// Over the rows the list shows (`navigableRows` ids); nil when the action item is not among them.
    static func position(of id: UUID, in shown: [UUID]) -> Position?
}
nonisolated enum BriefingRoute: Hashable, Sendable {
    case item(ActionItemKey)
    case note(String)       // a wikilink target or a vault-relative path, resolved by the note page
    case prep(note: String, meeting: String)   // a rail meeting row's prep note, drawn by the note page
    case digest
}
nonisolated struct BriefingStack: Equatable {
    private(set) var path: [BriefingRoute] = []
    var top: BriefingRoute? { path.last }
    mutating func push(_ route: BriefingRoute)       // no-op when route == top
    mutating func replaceTop(_ route: BriefingRoute) // the pager; on an empty stack, push
    mutating func back()
    mutating func back(to depth: Int)                // keep path[0...depth]
    mutating func popToList()
}
nonisolated enum BriefingBreadcrumb {
    struct Crumb: Equatable {
        enum Target: Equatable { case list, depth(Int) }
        let label: String
        let target: Target?    // nil: not a link (the section label, the current page)
    }
    /// "Daily Briefing", then per route: an item adds its section title, then its title; a note its name;
    /// a prep note "Meetings today" (not a link), then the meeting's name; the digest "Scout Digest".
    /// The last crumb is never a link.
    static func crumbs(_ path: [BriefingRoute], itemTitle: (ActionItemKey) -> (section: String, title: String)?)
        -> [Crumb]
    /// "people/priya#Role" -> "priya"; "Platform auth.md" -> "Platform auth".
    static func noteName(_ target: String) -> String
}
struct BriefingPageFrame<Content: View, Bar: View>: View {
    // breadcrumb row: "Back" (Esc keycap from ShortcutLabel), crumbs, optional pager ("k of N",
    // "Previous action item" / "Next action item"); scrolling content; optional bar pinned at the bottom
    init(crumbs: [BriefingBreadcrumb.Crumb], pager: BriefingPager.Position?, onBack: @escaping () -> Void,
         onCrumb: @escaping (BriefingBreadcrumb.Crumb.Target) -> Void, onPage: @escaping (UUID) -> Void,
         @ViewBuilder content: () -> Content, @ViewBuilder bar: () -> Bar)
}
// ActionItemsView
init(scoutDirectory: URL, actionItemsDirectory: URL, startingOn: Date? = nil,
     startingRoute: BriefingRoute? = nil, homeRequest: Int = 0)
// MainWindowView
nonisolated static func briefingHomeRequest(after request: SidebarItem, current: Int) -> Int
```

- [ ] **Step 1: Write `ActionItemKeyTests`** from parsed text (`ActionItemsParser.parse(text:sourceURL:sourceBytes:)`).

```swift
@Test func aTaggedActionItemIsFoundAfterALineIsAddedAbove()
// key of "- [ ] [#XI7391] Reply to Priya"; then the same file with "- [ ] [#IOTA] Book the room" above it
// -> find(...)?.task.shortPrefix == "XI7391" and its id differs from the first parse's
@Test func aTagMatchesWhateverItsCase()
@Test func anUntaggedLineIsFoundBySubjectAndPlace()
// two "- [ ] Follow up with Sam"; key of the second; a line added above -> finds the second (lineNumber pins it)
@Test func aDoneActionItemIsStillFound()          // moved to "✅ Done" -> found, task.done
@Test func anArchivedActionItemIsFound()          // inside a <details> group
@Test func aGoneActionItemFindsNothing()          // -> nil   (Review Focus 1)
@Test func thePagerCountsTheShownRows()
// ids [a, b, c]: position(of: b) == .init(index: 1, count: 3, previous: a, next: c); of a: previous nil;
// of an id not shown: nil
```

- [ ] **Step 2: Write `BriefingStackTests`.**

```swift
@Test func pushOpensAPageOverTheList()     // [] push(.digest) -> path [.digest], top .digest
@Test func pushingTheTopAgainDoesNothing()
@Test func backPopsOneAndTheLastBackShowsTheList()
@Test func backToADepthKeepsWhatIsBelow()  // [.item(k), .note("a"), .note("b")] back(to: 0) -> [.item(k)]
@Test func replaceTopSwapsOnlyTheTop()     // [.item(k1)] replaceTop(.item(k2)) -> [.item(k2)]
@Test func itemCrumbs()
// [.item(k)] with ("To Do", "Reply to Priya") -> labels ["Daily Briefing", "To Do", "Reply to Priya"],
// targets [.list, nil, nil]
@Test func noteOverItemCrumbs()
// [.item(k), .note("people/priya")] -> ["Daily Briefing", "To Do", "Reply to Priya", "priya"],
// targets [.list, nil, .depth(0), nil]
@Test func digestCrumbs()                  // [.digest] -> ["Daily Briefing", "Scout Digest"]
@Test func prepCrumbs()
// [.prep(note: "platform-standup/2026-12-08", meeting: "Platform standup")] ->
// ["Daily Briefing", "Meetings today", "Platform standup"], targets [.list, nil, nil]
@Test func noteNames()                     // "people/priya#Role" -> "priya", "Platform auth.md" -> "Platform auth"
```

- [ ] **Step 3: Add to `MainWindowViewGateTests`:**

```swift
@Test func goingToTheBriefingAsksItToShowTheList() {
    #expect(MainWindowView.briefingHomeRequest(after: .actionItems, current: 3) == 4)
    #expect(MainWindowView.briefingHomeRequest(after: .lab, current: 3) == 3)
}
```

- [ ] **Step 4: Run the three suites, see them fail.**
- [ ] **Step 5: Implement the pure types.** `ActionItemKey.init` counts `place` over the day's untagged top-level
  tasks with the same `matchableSubject` before this one.
- [ ] **Step 6: Host the stack in `ActionItemsView`.**
  - `@State private var stack = BriefingStack()`, seeded from `startingRoute`.
  - `body` becomes a `ZStack`: the current page content (environment banner, header, filter strip, content,
    bulk bar) with `.opacity(stack.top == nil ? 1 : 0)`, `.disabled(stack.top != nil)` and
    `.accessibilityHidden(stack.top != nil)`; above it, when `stack.top != nil`, `page(for: top)` on
    `DS.Paper.base`. The toast overlay sits on the `ZStack`, so a toast shows over a page too.
  - `page(for:)`: `.item(key)` resolves with `key.find(in: doc.sections)` on every body pass (cheap, and it
    follows reparses) and draws `BriefingPageFrame` with the title in `.display` serif; when it finds nothing,
    the frame's content is "This action item is no longer in this day's file." with Back. `.note`, `.prep` and
    `.digest` draw the frame with their crumbs and an empty body until Tasks 6 and 9.
  - The pager uses `navigableRows` ids; Previous / Next call `stack.replaceTop(.item(ActionItemKey(task, in:)))`.
  - Pushing sets `listFocused = false` and gives the page the keys (Task 5 adds the page's own container).
    When the stack empties, put `cursorTaskID` on the row of the action item last shown (resolve its key
    against the list's rows), page it in with `windows[...].reveal(index)` if needed, scroll to it with the
    existing `pendingScrollID` path, and set `listFocused = true` explicitly (`dsFocusOnAppear` only fires when
    nothing holds the keys).
  - The ⌘F button focuses the search only while `stack.top == nil`.
  - `.onChange(of: homeRequest) { stack.popToList() }`. The stack is not cleared on a day change.
- [ ] **Step 7: Wire `MainWindowView`.** `@State private var briefingHome = 0`; in both `requestedSidebar`
  handlers, `briefingHome = Self.briefingHomeRequest(after: requested, current: briefingHome)` before setting
  `selection`; pass `homeRequest: briefingHome` to `ActionItemsView`. Another page, then back, rebuilds the view
  and its stack is gone (accepted).
- [ ] **Step 8: Write `BriefingPageRenderTests`** (`AccessibilityTree.nodes(of:size:)` on `ActionItemsView` with
  the env objects `TabViewSmokeTests` injects, at 1280 x 860). The day file holds
  `- [ ] [#XI7391] Reply to Priya` and `- [ ] [#IOTA] Book the room` under `## 🔴 Urgent`.

```swift
@Test func anItemPageShowsItsBreadcrumb()
// startingRoute .item(key of XI7391): nodes contain label "Back", "Daily Briefing", "Urgent", "Reply to Priya",
// and "1 of 2"
@Test func aPageHidesTheListFromVoiceOver()
// same page: no node shows "Book the room" and none has the header search field's prompt (Review Focus 4)
@Test func aGoneActionItemSaysSo()
// key with tag "NTX" not in the file -> "This action item is no longer in this day's file." and "Back"
```

- [ ] **Step 9: Write two window tests** in `FocusContainerWindowTests+Pages.swift`, hosting `ActionItemsView`
  the way that file hosts its probes:
  - `tabOnAPageNeverReachesTheList`: with an item page up, pressing Tab 10 times never makes the list's
    focus sink or any list row control the first responder (Review Focus 4).
  - `backPutsTheCursorOnTheRow`: host with `startingRoute` set to the second row's key, click the frame's Back button
    (Task 5 adds an Esc variant), then the list holds the keys and the second row is the cursor row (exactly one
    `dsCursorRing` is drawn, on that row).
- [ ] **Step 10: Run `ActionItemKeyTests`, `BriefingStackTests`, `MainWindowViewGateTests`,
  `BriefingPageRenderTests`, `FocusContainerWindowTests`, `AccessibilityFoundationTests`, `PageLayoutTests`,
  `TabViewSmokeTests`, `PerfHarnessTests`, then `PageLiveUpdateTests` alone.** Pass. `PageLayoutTests` checks that
  `pageFitsWindowHeight` still holds: the frame sets no minimum height.
- [ ] **Step 11: Commit.** `feat(app): a page stack inside the Daily Briefing`

### Task 4: The context note's dates and the linked notes

Model tier: mechanical.

**Files:**
- Create: `apps/macos/Scout/ActionItems/LinkedNotes.swift`
- Create: `apps/macos/Scout/ActionItems/NoteFrontmatter.swift`
- Modify: `apps/macos/Scout/ActionItems/TaskContextNote.swift` (add `read`; `load` keeps its behaviour)
- Test: `apps/macos/ScoutTests/ActionItems/LinkedNotesTests.swift`,
  `apps/macos/ScoutTests/ActionItems/NoteFrontmatterTests.swift`,
  `apps/macos/ScoutTests/ActionItems/TaskContextNoteTests.swift`

**Interfaces:**
- Produces:

```swift
nonisolated struct NoteFrontmatter: Equatable, Sendable {
    let created: Date?
    let updated: Date?
    /// `created:` / `updated:` as `yyyy-MM-dd` or an ISO 8601 date-time, read in `timeZone`; nil otherwise.
    init(text: String, timeZone: TimeZone = .current)
    static func dayString(_ date: Date, calendar: Calendar, locale: Locale) -> String   // "December 8, 2026"
}
extension TaskContextNote {
    struct Note: Equatable, Sendable { let path: String; let body: String; let frontmatter: NoteFrontmatter }
    /// `path` is vault-relative ("action-items/context/XI7391.md"). Nil as `load` is nil.
    static func read(tag: String?, scoutDirectory: URL, timeZone: TimeZone = .current) -> Note?
}
nonisolated enum LinkedNotes {
    enum Place: Equatable, Sendable { case actionItem, contextNote }
    struct Entry: Equatable, Sendable, Identifiable {
        let target: String      // as written, alias dropped
        let name: String        // the alias when there is one, else BriefingBreadcrumb.noteName(target)
        let place: Place
        var id: String { target.lowercased() }
    }
    /// `[[...]]` from the subject, body and details (`TaskDetail.text`), then from the context note body;
    /// first seen wins, compared case-insensitively. Left out: targets starting with "#", ticket ids
    /// (`KBIndex.isTicketID`), and targets already shown as an `.entity` reference in `task.deepLinks`.
    static func collect(task: ActionTask, contextNote: String?) -> [Entry]
}
```

- [ ] **Step 1: Write the tests.**

```swift
// NoteFrontmatterTests (time zone Europe/Prague, calendar Gregorian, locale en_US)
@Test func readsCreatedAndUpdatedDays()
// "---\ntag: XI7391\ncreated: 2026-11-30\nupdated: 2026-12-08\n---\nBody" -> dayString(updated) == "December 8, 2026"
@Test func readsADateTime()                 // "updated: 2026-12-08T07:30:00+01:00" -> December 8, 2026
@Test func noFrontmatterMeansNoDates()      // both nil
@Test func anUnreadableDateIsNil()          // "updated: soon" -> nil
// TaskContextNoteTests
@Test func readGivesThePathBodyAndDates()   // path "action-items/context/XI7391.md", body "Body"
// LinkedNotesTests
@Test func linksOnTheLineComeBeforeLinksInTheNote()
// subject "Reply to [[people/priya]]", detail "see [[platform-auth|the auth note]]", note "[[people/sam]]"
// -> names ["priya", "the auth note", "sam"], places [.actionItem, .actionItem, .contextNote]
@Test func aNoteLinkedTwiceIsListedOnce()   // [[Platform-Auth]] on the line and [[platform-auth]] in the note
@Test func crossRefsAndTicketIdsAreNotNotes()   // "[[#IOTA]]", "[[PROJ-1234]]" -> []
@Test func aReferenceAlreadyShownIsLeftOut()    // "- Refs: [[people/priya]]" and "[[people/priya]]" in the body
```

- [ ] **Step 2: Run, see them fail.**
- [ ] **Step 3: Implement.** Use `Wikilink.matches(in:)` for the links. `TaskContextNote.read` reads the file
  once, parses the frontmatter, then strips it as `load` does; build its path from `VaultLayout.contextNotesDir`.
- [ ] **Step 4: Run the three suites and `TaskContextNoteTests`.** Pass.
- [ ] **Step 5: Commit.** `feat(app): an action item's linked notes and its context note's dates`

### Task 5: The item page

Model tier: design judgment.

**Files:**
- Create: `apps/macos/Scout/ActionItems/Views/ActionItemPage.swift`
- Create: `apps/macos/Scout/ActionItems/ActionItemPageKeys.swift`
- Modify: `apps/macos/Scout/ActionItems/Views/TaskActionsView.swift` (two optional parameters)
- Modify: `apps/macos/Scout/ActionItems/Views/TaskCardView.swift` (`canComment`, `canChangeComments` move out)
- Modify: `apps/macos/Scout/ActionItems/ActionItemsView.swift` (`page(for:)`'s `.item` case, "Open on today")
- Modify: `apps/macos/ScoutTests/Utilities/FocusContainerGuardTests.swift` (`cursorRings`)
- Test: `apps/macos/ScoutTests/ActionItems/ActionItemPageKeysTests.swift`,
  `apps/macos/ScoutTests/ActionItems/ActionItemPageTests.swift`,
  `apps/macos/ScoutTests/ActionItems/DoneTaskCommentsTests.swift`,
  `apps/macos/ScoutTests/Shell/BriefingPageRenderTests.swift`,
  `apps/macos/ScoutTests/Utilities/FocusContainerWindowTests+Pages.swift`

**Interfaces:**
- Consumes: `ActionItemKey`, `BriefingPager`, `BriefingPageFrame`, `BriefingStack` (Task 3);
  `ActionItemWrites.submit` (Task 2); `TaskContextNote.read`, `NoteFrontmatter`, `LinkedNotes.collect` (Task 4).
- Produces:

```swift
nonisolated enum CommentRules {        // moved from TaskCardView, same rules
    static func canComment(_ task: ActionTask) -> Bool
    static func canChangeComments(_ task: ActionTask, writesEnabled: Bool) -> Bool
}
nonisolated enum ActionItemPageKeys {
    enum Action: Equatable { case done, snooze, reopen, back }
    /// "d" done (open, writable), "s" snooze (open, writable), "r" reopen (done, writable), Esc back.
    /// Nil whenever `ownsKeys` is false: the comment box, the agent prompt or a popover has the keys.
    static func action(for key: KeyEquivalent, modifiers: EventModifiers, done: Bool, writable: Bool,
                       ownsKeys: Bool) -> Action?
}
struct ActionItemPage: View {
    struct Fact: Equatable { let label: String; let value: String }
    /// Priority (the section title), Workstream (`fields.topic`, when set), Tag ("#XI7391"),
    /// Note created / Note updated (when the frontmatter has them), in that order.
    static func facts(task: ActionTask, section: ActionSection, note: TaskContextNote.Note?,
                      calendar: Calendar, locale: Locale) -> [Fact]
    /// "Read only: this is Tuesday, December 8."
    static func readOnlyLine(day: Date, calendar: Calendar, locale: Locale) -> String
    // inputs: task, section, displayedDate, today, scoutDirectory, crumbs, pager, onOp, onBack, onCrumb,
    // onPage, openNote: (String) -> Void, openOnToday: () -> Void
}
// TaskActionsView gains:
var startAgent: (() -> Void)? = nil        // when set: a "Start an agent session" button, and the launch menu
                                           // becomes LaunchClaudeMenu(style: .icon)
var snoozeShown: Binding<Bool>? = nil      // when set: the S key opens the same popover
```

- [ ] **Step 1: Write `ActionItemPageKeysTests`.**

```swift
@Test func lettersActOnAnOpenActionItem()
// "d" -> .done, "s" -> .snooze, "r" -> nil (done false, writable true, ownsKeys true)
@Test func reopenOnlyOnADoneActionItem()    // done true: "r" -> .reopen, "d" -> nil, "s" -> nil
@Test func escapeGoesBack()                 // .escape -> .back, done either way, writable either way
@Test func nothingWritesOnAReadOnlyDay()    // writable false: d, s, r -> nil; escape -> .back
@Test func lettersInTheCommentBoxAreText()  // ownsKeys false: d, s, r, escape -> nil   (Review Focus 3)
@Test func aModifiedLetterIsNotAnAction()   // "d" with .command -> nil
```

- [ ] **Step 2: Write `ActionItemPageTests`** (calendar Gregorian, time zone `UTC`, locale `en_US`).

```swift
@Test func factsListOnlyWhatTheAppHas()
// task in "To Do" with "  - Topic: Billing", tag XI7391, note created 2026-11-30 updated 2026-12-08 ->
// [("Priority","To Do"), ("Workstream","Billing"), ("Tag","#XI7391"), ("Note created","November 30, 2026"),
//  ("Note updated","December 8, 2026")]
@Test func factsWithoutANoteOrWorkstream()   // -> [("Priority","Urgent"), ("Tag","#XI7391")]
@Test func readOnlyLineNamesTheDay()         // 2026-12-08 -> "Read only: this is Tuesday, December 8."
```

  In `DoneTaskCommentsTests`, point the two rule tests at `CommentRules` (values unchanged).

- [ ] **Step 3: Run, see them fail.**
- [ ] **Step 4: Build `ActionItemPage`** inside `BriefingPageFrame`:
  - Header: priority dot (`DS.priorityColor(task.snoozedFromKind ?? section.kind)`), title
    (`InlineMarkdownText(task.subject)`, `.display` serif), meta chips: `#TAG`, the workstream when set, the
    carried chip and the snooze date (the existing `TaskChip` kinds).
  - Main column: `TaskBodyView(rawBody: task.body)` and `TaskDetailsView(details:)` as the expanded card shows
    them (fields included); "Context note" label with `note.path` and "updated {dayString}" in `.label`, then
    `MarkdownBodyView(blocks: MarkdownBodyBlock.blocks(from: note.body))`, or "This action item has no context
    note yet."; the note is read with `TaskContextNote.read` in `.task(id: task.shortPrefix)`, never in `body`.
    Then "Comments": `CommentListView` (edit and delete gated by `CommentRules.canChangeComments`) and, when
    `CommentRules.canComment(task)` and the day is writable, `CommentComposerView`, whose ⌘↵ sends as today.
  - Side column (`BriefingLayout.railWidth` wide; below the main column when the page is narrower than
    `BriefingLayout.minListWidth + railWidth`): "Details" (the `facts`), "References" (`TaskLinksView(links:
    task.deepLinks, ...)`), "Linked notes" (each `LinkedNotes.Entry` a link row with the sublabel "linked on
    the action item" or "linked in the context note"; a click calls `openNote(entry.target)`, which pushes
    `.note`). One way to open a note: the page sets `.environment(\.openKBNote, StableAction { openNote($0) })`
    on itself, so a References entry that is a note (`.entity`) and an inline `[[wikilink]]` in the summary
    open on the stack exactly like a linked note. Non-note references (PRs, tickets, Slack threads, URLs) open
    what they open today. The note page's own "Open in Knowledge Base" keeps the window-level `openKBNote`.
  - Bar pinned at the bottom: on a writable day `TaskActionsView(task:kind:displayedDate:scoutDirectory:
    doneShortcut: nil, onOp:, startAgent:, snoozeShown:)`; Done, Snooze with its presets, Copy with its formats,
    "Start an agent session" (opens `PromptBox(context:session:scoutDirectory:isOpen:leadingInset: 0)` above the
    bar, context `BoardPrompt.step(...)` as the card builds it), the launch menu as an icon; Reopen for a done
    action item. On an earlier day the bar is `readOnlyLine` with an "Open on today" button instead.
  - Keys: `.dsFocusContainer($pageFocused, showsCursor: pageOwnsKeys)` around the page with
    `.dsCursorRing(pageOwnsKeys, cornerRadius: 10)` on the header block; `.onKeyPress(phases: .down)` maps
    through `ActionItemPageKeys.action`; `ownsKeys` is `pageFocused && !editorFocused && !snoozeShown &&
    !asking`, where `editorFocused` comes from `CommentEditorFocusedKey` (the composer and `PromptBox` both
    publish it). `pageFocused = true` on appear. Tooltips name the keys ("Mark done (D)").
  - Add `"ActionItems/Views/ActionItemPage.swift": "ActionItems/Views/ActionItemPage.swift"` to
    `FocusContainerGuardTests.cursorRings`.
- [ ] **Step 5: "Open on today".** In `ActionItemsView`, `displayedDate = Self.today()`; the route stays, so the
  page resolves the key against today's file once it loads. When nothing matches on today, the missing state
  reads "#XI7391 is not in today's file." (or "This action item is not in today's file." without a tag); on any
  other day it stays "This action item is no longer in this day's file."
- [ ] **Step 6: Add render tests** to `BriefingPageRenderTests` (the Task 3 file, a context note
  `action-items/context/XI7391.md` with frontmatter `updated: 2026-12-08` and body "Waiting on [[people/sam]]",
  and `- [x] [#IOTA] Book the room` under Done):

```swift
@Test func todaysItemPageCanBeActedOn()
// labels "Done" (enabled), "Snooze", "Copy", "Start an agent session"; texts "Context note",
// "action-items/context/XI7391.md", "Waiting on", "Linked notes", "sam", "linked in the context note"
@Test func anEarlierDaysItemPageIsReadOnly()
// startingOn yesterday: text "Read only: this is ..." and button "Open on today"; no "Done" button
@Test func aDoneItemPageOffersReopen()        // IOTA: "Reopen", no "Done"
@Test func noContextNoteSaysSo()              // "This action item has no context note yet."
@Test func theBarFollowsTheClock()
// today's page; the same view rendered with today injected as the next day shows the read-only line
// (Review Focus 2)
```

  To inject the clock, `ActionItemsView` takes `var now: () -> Date = { ActionItemsDay.today() }` and uses it
  where it calls `Self.today()`; tests pass a fixed date.

- [ ] **Step 7: Add window tests** in `FocusContainerWindowTests+Pages.swift`: `dOnThePageMarksDone` (the
  `RecordingRunner` gets one `mark-done` call), `dInTheCommentBoxIsText` (the composer's text ends with "d",
  no call; Review Focus 3), `escInTheCommentBoxClosesTheBoxNotThePage`, the Esc variant of
  `backPutsTheCursorOnTheRow`, and `aNoteReferenceOpensOnTheStack` (the action item has
  `  - Refs: [[people/priya]] PROJ-1234`; a click on the "priya" reference leaves the window on Daily Briefing,
  `appState.requestedSidebar` stays nil, and the crumbs end in "priya"; until Task 6 the pushed page's body is
  empty).
- [ ] **Step 8: Run `ActionItemPageKeysTests`, `ActionItemPageTests`, `DoneTaskCommentsTests`,
  `BriefingPageRenderTests`, `FocusContainerWindowTests`, `FocusContainerGuardTests`, `ShortcutLabelGuardTests`,
  `ComponentSmokeTests`, and the style guard suites.** Pass. In a Debug build, open an action item with a long
  context note and check the page scrolls and the bar stays put.
- [ ] **Step 9: Commit.** `feat(app): the action item page`

### Task 6: The note page (read only)

Model tier: integration.

**Files:**
- Create: `apps/macos/Scout/ActionItems/Views/BriefingNotePage.swift`
- Modify: `apps/macos/Scout/ActionItems/ActionItemsView.swift` (`page(for:)`'s `.note` and `.prep` cases)
- Modify: `apps/macos/Scout/Shell/MainWindowView.swift` (`.actionItems` case: add
  `.environmentObject(appState.knowledgeBaseService)`)
- Test: `apps/macos/ScoutTests/Shell/BriefingPageRenderTests.swift`

**Interfaces:**
- Consumes: `BriefingRoute.note`, `BriefingBreadcrumb.noteName`, `BriefingPageFrame` (Task 3); `NoteFrontmatter`
  (Task 4); `KBNoteRequest.outcome(target:state:resolve:)`, `KBNoteRequest.fallbackURL(for:)`,
  `KBEditorView.obsidianURL(forRelativePath:)`, `KnowledgeBaseService.load()`, `.resolveWikilink(_:)`,
  `.readFile(_:)`.
- Produces: `struct BriefingNotePage: View` with `let target: String` (for `.prep`, its `note`), `scoutDirectory`, the frame's inputs,
  `push: (BriefingRoute) -> Void`, `openInKnowledgeBase: (String) -> Void`. Only this view declares
  `@EnvironmentObject var knowledgeBase: KnowledgeBaseService`, so `ActionItemsView` hosts in tests without it
  as long as no note page is shown.

How the page gets the index: the Daily Briefing shares `appState.knowledgeBaseService` with the Knowledge Base
page. On appear the note page calls `knowledgeBase.load()` (a no-op when the index is loaded and watched; the
first time it starts the scan and the watcher, as visiting the Knowledge Base does) and goes by
`KBNoteRequest.outcome`: `.wait` shows a `ProgressView`; `.open(path)` reads
`scoutDirectory.appendingPathComponent(path)` and renders it; `.fallback` shows the fallback state. Listing the
linked notes never needs the index (Task 4); only opening one does.

- [ ] **Step 1: Write the render tests** (write `knowledge-base/people/priya.md` with
  `updated: 2026-12-08` and body "Priya owns the tracing job. See [[people/sam]]." into the `SmokeVault`, then
  `await knowledgeBaseService.reparseAndWait()`; inject the service as an environment object):

```swift
@Test func aKnownNoteShowsItsPage()
// startingRoute .note("people/priya"): crumbs "Daily Briefing", "priya"; buttons "Open in Knowledge Base",
// "Open in Obsidian"; texts "knowledge-base/people/priya.md" and "updated December 8, 2026"; a node labelled "Note"
@Test func anUnknownNoteFallsBackToObsidian()
// .note("people/nobody") -> "This note is not in the knowledge base." and "Open in Obsidian"; no "Note" node
// (Review Focus 5)
@Test func aVaultWithoutAKnowledgeBaseFallsBack()
// knowledge-base folder removed, service state .missing -> the same fallback   (Review Focus 5)
@Test func aLoadingIndexWaits()               // fresh service, state .idle at render -> a progress indicator, no fallback text
```

- [ ] **Step 2: Run, see them fail.**
- [ ] **Step 3: Build `BriefingNotePage`.** Header: the note's name (`noteName`) in `.display` serif; meta: the
  vault-relative path and "updated {dayString}" from `NoteFrontmatter` when set. Body:
  `KBReaderWebView(source: .constant(text), resolve: { knowledgeBase.resolveWikilink($0) }, editable: false)`,
  with `.environment(\.kbWikilinkHandler) { target in push(.note(target)); return true }` so a link inside the
  note opens on the stack. Side: "Open in Knowledge Base" (calls `openInKnowledgeBase(path)`, wired to the
  existing `openKBNote` action, which switches pages) and "Open in Obsidian". Fallback state: "This note is not in
  the knowledge base." with "Open in Obsidian" (`KBNoteRequest.fallbackURL(for: target)`). No bar.
- [ ] **Step 4: Run `BriefingPageRenderTests`, `TaskRefRoutingTests`, `PageLayoutTests`, `TabViewSmokeTests`.** Pass.
- [ ] **Step 5: Commit.** `feat(app): a linked note opens as a read-only page in the Daily Briefing`

### Task 7: Action items in the List are rows

Model tier: design judgment.

**Files:**
- Create: `apps/macos/Scout/ActionItems/Views/ActionItemRow.swift`
- Modify: `apps/macos/Scout/ActionItems/Views/SectionView.swift` (task rows, `archiveGroup`, `completedList`;
  `openDoneIDs` goes)
- Modify: `apps/macos/Scout/ActionItems/ActionItemsView.swift` (`listContent`'s Return / Space handler)
- Modify: `apps/macos/Scout/ActionItems/ActionItemsKeyboard.swift` (`ToggleRequest` becomes an open request)
- Modify: `apps/macos/ScoutTests/Utilities/FocusContainerGuardTests.swift` (`cursorRings`: ActionItemsView now
  maps to `ActionItems/Views/ActionItemRow.swift`)
- Test: `apps/macos/ScoutTests/ActionItems/ActionItemRowTests.swift`,
  `apps/macos/ScoutTests/Shell/TabViewSmokeTests.swift`,
  `apps/macos/ScoutTests/Utilities/FocusContainerWindowTests+Pages.swift`

**Interfaces:**
- Consumes: `ActionItemKey` (Task 3), `ActionItemWrites.submit` (Task 2),
  `PromptBox(..., leadingInset:)` (Task 1).
- Produces:

```swift
struct ActionItemRow: View {
    enum QuickAction: Equatable { case done, snooze, copy, agent, reopen
        var needsWrites: Bool    // done, snooze, reopen
    }
    /// Open: done, snooze, copy, agent. Done: reopen.
    static func quickActions(for task: ActionTask) -> [QuickAction]
    static func showsSummary(_ density: ActionItemsDisplay.Density) -> Bool   // compact: false
    enum Tap: Equatable { case open, toggleSelection }
    static func tap(selecting: Bool) -> Tap
    // inputs: task, kind, displayedDate, scoutDirectory, selection: Binding<Set<UUID>>?, density, fields,
    // onOp, open: () -> Void
}
// SectionView gains: let openItem: (ActionTask) -> Void
// ActionItemsKeyboardContext: `toggleRequest` is replaced by `openRequest: OpenRequest?` (`id`, `serial`)
```

- [ ] **Step 1: Write `ActionItemRowTests`.**

```swift
@Test func anOpenRowOffersDoneSnoozeCopyAndAnAgent()   // [.done, .snooze, .copy, .agent]
@Test func aSnoozedRowOffersTheSame()                   // no unsnooze
@Test func aDoneRowOffersReopen()                       // [.reopen]
@Test func copyAndTheAgentNeedNoWrites()                // needsWrites: copy false, agent false, done true
@Test func compactHidesTheSummary()
@Test func aTapOpensUnlessSelecting()                   // tap(selecting: false) == .open; true -> .toggleSelection
```

- [ ] **Step 2: Extend the render test** `earlierDayShowsBannerAndNoWriteControls` in `TabViewSmokeTests` (this
  is the follow-up from the previous review, written once, for rows): add `- [x] [#IOTA] Book the room` under
  Done in the fixture, then for each day

```swift
let agent = nodes.filter { $0.label == "Start an agent session" }
#expect(agent.count == 1, "only the open action item has one:\n\(dump)")
#expect(agent.first?.isEnabled == true, "the agent button stays on (earlier=\(isEarlier)):\n\(dump)")
#expect(markDone?.isEnabled == !isEarlier)   // existing
#expect(nodes.contains { $0.label == "Open action item" })
```

- [ ] **Step 3: Run, see them fail.**
- [ ] **Step 4: Build `ActionItemRow`.** One line of layout, from the prototype's `rowHtml`:
  - the select-mode checkbox (`selectionButton` from the card, same labels), a priority dot, then a text column:
    title (`InlineMarkdownText(task.subject)`, serif, 1 line), the summary (`task.summary`, 2 lines, only when
    `showsSummary`), reference chips (`TaskChip.chips(for:carriedLabel:)` filtered by the card's
    `visibleChips(_:fields:)`, so the View menu's fields apply), and a meta line with `#TAG`, the workstream
    (`fields.topic`) when set, the trailing status (Done pill, snooze date or plan chip, as the card's
    `trailingStatus`) and the quick actions;
  - a trailing chevron `Button` labelled "Open action item";
  - quick actions as icon buttons with the card's labels ("Mark done" with
    `keyboard.doneShortcut(for: task.id)`, "Snooze" with `SnoozePopoverView`, "Copy this action item" (Full
    context, `TaskActionsView.copy`), "Start an agent session" (help "Tell Claude what to do about this action
    item"; opens `PromptBox(..., leadingInset: 14)` under the row), "Reopen"); write actions
    `.disabled(!writesEnabled)`. They are always in the hierarchy (so ⌘↵ and VoiceOver reach them) and fade in
    by opacity on the row's own `@State hovered` or when the row is the cursor row;
  - `.editorialCard`-free: a row is a hairline-separated line (`EditorialRule`) with the cursor ring
    `.dsCursorRing(keyboard.ringID == task.id)`, the `highlightedTaskID` outline SectionView draws today, and the
    card's `simultaneousGesture` that makes it the cursor row. A tap on the row (`.contentShape(Rectangle())`)
    calls `open()` or toggles selection per `tap(selecting:)`; buttons inside keep their own clicks. The
    context menu keeps Reopen / Mark Done / Snooze presets / Copy / Copy As and swaps Expand for "Open".
  - Sub-items (`indentLevel > 0`) keep the card's `nestedRow` look, moved into this file.
- [ ] **Step 5: Use rows.** In `SectionView`, task sections, archive groups and Recently completed draw
  `ActionItemRow` (Recently completed keeps its one-line look and opens the page on click; `openDoneIDs` goes).
  `ActionItemsView` passes `openItem: { stack.push(.item(ActionItemKey($0, in: doc.sections))) }`. The Return /
  Space handler bumps `openRequest`, which `ActionItemsView` turns into the same push for `cursorTaskID`.
- [ ] **Step 6: Add a window test** `returnOnTheCursorRowOpensItsPage` in `FocusContainerWindowTests+Pages.swift`:
  arrow down to the second row, press Return, the page's crumbs show its title; ⌘↵ on a cursor row still marks it
  done (one `mark-done` call).
- [ ] **Step 7: Run `ActionItemRowTests`, `TabViewSmokeTests`, `FocusContainerWindowTests`,
  `FocusContainerGuardTests`, `KeyboardListNavigationTests`, `ActionItemsLayoutWindowTests`, `TaskWindowTests`,
  `ListFoldingTests`, `DisplayProfileRenderTests`, `PageLayoutTests`, `PerfHarnessTests`, then
  `PageLiveUpdateTests` alone.** Pass. `PerfHarnessTests` must report the row's layout time at or under the
  collapsed card's; if it does not, stop and report. Scroll a long day in a Debug build and check the CPU settles.
- [ ] **Step 8: Commit.** `feat(app): action items in the List are rows that open their page`

### Task 8: Cards go

Model tier: integration (wide but rote).

**Files:**
- Delete: `apps/macos/Scout/ActionItems/Views/TaskCardView.swift`
- Modify: `apps/macos/Scout/ActionItems/Views/ActionItemRow.swift` (receives `plainState`, `visibleChips`,
  `trailingStatus`, `planChipLabel`, `planChipHelp` from the card)
- Modify: `apps/macos/Scout/Shell/ActionItemsDisplaySection.swift`, `apps/macos/Scout/Profile/DisplayProfile.swift`
  (`Fields` doc comment), `apps/macos/Scout/Profile/ActionItemsDisplayMenu.swift` (any "card" wording)
- Test (rename or rewrite): `TaskCardAskClaudeTests.swift` -> `ActionItemRowAgentTests.swift`,
  `CardDisplayRulesTests.swift` -> `RowDisplayRulesTests.swift`, `PlanMarksTests.swift`,
  `TaskTextSelectionTests.swift`, `ComponentSmokeTests.swift`, `PerfHarnessTests.swift`,
  `FocusContainerWindowTests+FreshPage.swift`, `FocusContainerWindowTests+Pages.swift`,
  `ShortcutLabelGuardTests.swift`, `CardClickFocusTests.swift` (names only)

**Interfaces:**
- Consumes: `ActionItemRow` (Task 7), `ActionItemPage` (Task 5).
- Produces: `ActionItemRow.plainState(_:kind:)`, `ActionItemRow.visibleChips(_:fields:)`,
  `ActionItemRow.trailingStatus(...)`, `ActionItemRow.planChipLabel(...)`, `ActionItemRow.planChipHelp(...)`,
  same signatures as on the card. `CardClickFocus` keeps its name.

- [ ] **Step 1: Move the tests first**, each to the new owner, values unchanged:
  - `TaskCardAskClaudeTests` -> `ActionItemRowAgentTests`, suite `"Action item row: start an agent session"`,
    `TaskCardView.plainState` -> `ActionItemRow.plainState`.
  - `CardDisplayRulesTests` -> `RowDisplayRulesTests`: keep the `visibleChips` cases on `ActionItemRow`; delete
    the `startsExpanded` and `opensForLink` cases (in-place expand is gone).
  - `PlanMarksTests`: `TaskCardView.` -> `ActionItemRow.`.
  - `TaskTextSelectionTests` "an open card's body, sub-bullets and comments can be copied" renders
    `ActionItemPage` instead and is renamed "an action item page's body, sub-bullets and comments can be copied".
  - `ComponentSmokeTests`: "a task card renders across its states" and "compact and with every field flipped"
    render `ActionItemRow`; "task actions render" adds a case with `startAgent` set.
  - `PerfHarnessTests`: build rows where it built cards; keep its budgets.
  - Window probes `FreshCards` and `CardsProbe` build `ActionItemRow`. "a card's ref link is one Tab stop" ->
    "a row's ref chip is one Tab stop"; "Add comment in a card: the editor it opens has the keys" and the two
    "click on a card while a field / another card's comment editor has the keys" cases move to an
    `ActionItemPage` probe (the composer lives there now).
  - `ShortcutLabelGuardTests` "Done binds ⌘↵ only on the current card, and never over a comment editor" reads
    "current row" and scans `ActionItemRow.swift`.
- [ ] **Step 2: Run them, see them fail** (the row has no `plainState` etc. yet).
- [ ] **Step 3: Move the statics** to `ActionItemRow`, delete `TaskCardView.swift`, drop `opensForLink`,
  `startsExpanded` and the `density` `.onChange` that re-expanded cards.
- [ ] **Step 4: Reword Settings and docs.** Density help: "List and Board: Compact hides the summary line under
  each action item." Fields: "on action item rows" in place of "on collapsed cards"; the comment count help
  "how many comments an action item has, on its row". `ActionItemsDisplay.Fields` doc: "What a List row and a
  Board card show. The action item page always shows everything." Search `Scout/` for "card" in user-facing
  strings of the List and fix the ones that mean a List card.
- [ ] **Step 5: Run every suite named in Files, plus `DisplayProfileRenderTests`, `DoneTaskCommentsTests`,
  `TaskRefRoutingTests`, `FocusContainerGuardTests` and the style guard suites.** Pass. `grep -rn "TaskCardView"
  apps/macos` finds nothing.
- [ ] **Step 6: Commit.** `refactor(app): the List's cards and in-place expand are gone`

### Task 9: The digest page

Model tier: integration.

**Files:**
- Create: `apps/macos/Scout/ActionItems/Views/DigestPage.swift`
- Create: `apps/macos/Scout/ActionItems/Views/DigestFileRow.swift` (lifted from `DigestCard.fileRow`)
- Modify: `apps/macos/Scout/ActionItems/Views/BriefingRail.swift` (`BriefingRail` inputs, `DigestCard`)
- Modify: `apps/macos/Scout/ActionItems/ActionItemsView.swift` (`rail(_:)`, `page(for:)`'s `.digest` case)
- Test: `apps/macos/ScoutTests/ActionItems/BriefingLayoutTests.swift`,
  `apps/macos/ScoutTests/Shell/BriefingPageRenderTests.swift`, `apps/macos/ScoutTests/Shell/PageLayoutTests.swift`

**Interfaces:**
- Consumes: `DigestContent`, `BriefingRail.Content.digestTime(title:)`, `BriefingRoute.digest` and `.note`.
- Produces:

```swift
// BriefingRail(content:day:today:openNote:openDigestNote:openDigest:)
//   openNote: meeting prep links (unchanged here; Task 10 points them at the stack)
//   openDigestNote: (String) -> Void   // a digest row: pushes .note
//   openDigest: () -> Void             // pushes .digest
extension BriefingRail.DigestCard {
    /// "Full digest (5)" when more files than `filesShown`, else "Full digest".
    static func moreLabel(fileCount: Int) -> String
}
struct DigestFileRow: View { let file: DigestContent.FileLine; let lineLimit: Int?; let open: (String) -> Void }
struct DigestPage: View   // section, content, day, time, crumbs, onBack, onCrumb, openNote
```

- [ ] **Step 1: Write the tests.**

```swift
// BriefingLayoutTests
@Test func fullDigestNamesTheCountOnlyWhenRowsAreHidden()
// moreLabel(fileCount: 2) == "Full digest", 3 -> "Full digest", 5 -> "Full digest (5)"
// BriefingPageRenderTests (a digest with 5 "Files to Review" lines and "### KB Growth Today" / "- 116 entities")
@Test func theRailCardShowsThreeRowsAndALinkToTheDigest()
// list: 3 file names of 5, a button "Full digest (5)", no "Show all"
@Test func theDigestPageShowsEveryRow()
// startingRoute .digest: crumbs "Daily Briefing", "Scout Digest"; title "Scout Digest"; all 5 names;
// "Knowledge base growth" and "116 entities"; the summary text
@Test func aDigestWithoutHeadingsShowsItsLinesAsWritten()    // `other` lines appear on the page
@Test func theRailsFirstRowsAreButtonsToTheNotePage()
// the rail card's three rows with a wikilink are buttons labelled with the note's name
@Test func aDayWithoutADigestSaysSo()                         // "This day's file has no Scout Digest." and "Back"
```

- [ ] **Step 2: Run, see them fail.**
- [ ] **Step 3: Build.** `DigestCard` keeps its first three rows (`DigestFileRow`, 2 lines) and replaces the
  in-place "Show all" / "Show less" with a link button `moreLabel(...)` calling `openDigest`; growth lines move to
  the page (the card shows them only when it has no files, as today); `RailArchive` stays on the card. The rail's
  first three digest rows call `openDigestNote`, so they open on the stack exactly like the page's rows. `DigestPage` in `BriefingPageFrame`: title "Scout Digest" in `.display`
  serif with the day title (`BriefingHeaderModel.dayTitle`) and "digest of HH:MM" when `time` is set; the
  summary (`InlineMarkdownText`); "Files to Review" with the count and every `DigestFileRow` (no line limit),
  each opening the note page; "Knowledge base growth" with the `growth` lines; then `other` lines as written.
- [ ] **Step 4: Add a window test** `aRailDigestRowOpensTheNotePage` in `FocusContainerWindowTests+Pages.swift`:
  click the rail card's first file row; the window stays on Daily Briefing (`appState.requestedSidebar` stays nil)
  and the crumbs read "Daily Briefing", "platform-auth".
- [ ] **Step 5: Run `BriefingLayoutTests`, `DigestContentTests`, `BriefingPageRenderTests`, `PageLayoutTests`
  (including `archivedMeetingsAndGrowthOnlyDigestKeepTheirCards`), `FocusContainerWindowTests`.** Pass.
- [ ] **Step 6: Commit.** `feat(app): the full Scout Digest as a page`

### Task 10: Other ways in: cross-references, context-note links, meeting prep and the Board

Model tier: integration.

**Files:**
- Modify: `apps/macos/Scout/ActionItems/ActionItemsView.swift` (`revealTagged`, `rail(_:)`, every place that
  pushes `.note`, the Board's construction)
- Modify: `apps/macos/Scout/ActionItems/ActionItemKey.swift` (add `tagged`, `BriefingLinkRoute`)
- Modify: `apps/macos/Scout/ActionItems/Views/BriefingNotePage.swift` (its `kbWikilinkHandler` goes through
  `BriefingLinkRoute`)
- Modify: `apps/macos/Scout/ActionItems/Views/BoardView.swift`, `apps/macos/Scout/ActionItems/Views/BoardCardView.swift`
- Modify: `apps/macos/Scout/ActionItems/Views/ActionItemPage.swift` (its chips push)
- Test: `apps/macos/ScoutTests/ActionItems/ActionItemKeyTests.swift`,
  `apps/macos/ScoutTests/ActionItems/TaskRefRoutingTests.swift`, `apps/macos/ScoutTests/Shell/ComponentSmokeTests.swift`,
  `apps/macos/ScoutTests/Shell/BriefingPageRenderTests.swift`,
  `apps/macos/ScoutTests/Utilities/FocusContainerWindowTests+Pages.swift`

**Interfaces:**
- Produces:

```swift
extension ActionItemKey {
    /// The key of the action item tagged `tag` anywhere in the day (Done and archive groups included), or nil.
    static func tagged(_ tag: String, in sections: [ActionSection]) -> ActionItemKey?
}
nonisolated enum BriefingLinkRoute {
    /// Where a note link opened from the Daily Briefing goes. A link to another action item's context note
    /// (`action-items/context/<TAG>`, with or without `.md`, a `|alias` or a `#heading`) is `.item` when the tag
    /// is in the day, else `.note(target)` (the note page then falls back to Obsidian: context notes are
    /// outside the knowledge-base index). Any other target is `.note(target)`.
    static func route(for target: String, in sections: [ActionSection]) -> BriefingRoute
}
// BoardView(columns:scoutDirectory:density:fields:openList:openItem:) with openItem: ((ActionTask) -> Void)? = nil
// BoardCardView gains var onOpen: (() -> Void)? = nil
```

- [ ] **Step 1: Write the tests.**

```swift
// ActionItemKeyTests
@Test func aCrossRefFindsADoneActionItemToo()   // "#iota" with IOTA under Done -> key with tag "IOTA"
@Test func aCrossRefToAnotherDayFindsNothing()  // "NTX" -> nil
@Test func aContextNoteLinkOpensItsActionItem()
// "action-items/context/XI7391" and "action-items/context/XI7391.md|why" with XI7391 in the day
// -> .item(key with tag "XI7391")
@Test func aContextNoteLinkOutsideTheDayIsANote()
// "action-items/context/NTX" -> .note("action-items/context/NTX")
@Test func anyOtherLinkIsANote()                // "people/priya" -> .note("people/priya")
// BriefingPageRenderTests
@Test func aPrepNoteShowsItsPage()
// startingRoute .prep(note: "platform-standup/2026-12-08", meeting: "Platform standup") with that note under
// knowledge-base/: crumbs "Daily Briefing", "Meetings today", "Platform standup"; "Open in Knowledge Base";
// a node labelled "Note"
@Test func aContextNoteLinkToAnUnknownTagFallsBack()
// startingRoute .note("action-items/context/NTX") -> "This note is not in the knowledge base." and
// "Open in Obsidian"
// ComponentSmokeTests
@Test("a board card with onOpen offers to open its action item")
// BoardCardView(..., onOpen: {}) has a button labelled "Open action item: Reply to Priya"; without onOpen, none
```

- [ ] **Step 2: Run, see them fail.**
- [ ] **Step 3: Implement.** Every push of `.note` from the Daily Briefing (linked notes and note references on
  the item page, inline wikilinks, digest rows, links inside a note page) goes through
  `BriefingLinkRoute.route(for:in:)` with the displayed day's sections. The rail's `openNote` for a meeting row's
  Prep link pushes `.prep(note: prepNote, meeting: row.name)` instead of switching to the Knowledge Base tab;
  `page(for:)` draws `.prep` with `BriefingNotePage` (read only; the meeting page with Prep, Notes and Synthesis
  is slice 3). `revealTagged(tag)` pushes `.item(key)` when `ActionItemKey.tagged` finds it (from a
  page, on top of that page, so Back returns there); otherwise the existing toast, worded
  "#\(tag) isn't in this day's file.". The scroll-and-highlight path stays for Back (Task 3) and Reopen
  (`revealReopened`). On the item page, `.crossRef` chips call the same action. The Board passes `openItem`; a
  board card with `onOpen` makes its title a `.plainHit` `Button` (keyboard and VoiceOver) labelled
  "Open action item: <plain subject>" and opens on a tap anywhere on the card (`.contentShape` + `.onTapGesture`;
  the launch menu and chips keep their clicks). Workstreams rows are left as they are.
- [ ] **Step 4: Add window tests** in `FocusContainerWindowTests+Pages.swift`: `aMeetingPrepLinkOpensOnTheStack`
  (click "Prep" on the rail's "Platform standup" row; `appState.requestedSidebar` stays nil and the crumbs read
  "Daily Briefing", "Meetings today", "Platform standup") and `aContextNoteLinkOpensTheOtherActionItem` (on the
  page of XI7391, whose context note links `[[action-items/context/IOTA]]`, click "IOTA" under Linked notes; the
  crumbs end in IOTA's title and Back returns to XI7391's page).
- [ ] **Step 5: Update `TaskRefRoutingTests`** where it pins the cross-ref toast text, then run
  `ActionItemKeyTests`, `TaskRefRoutingTests`, `ComponentSmokeTests`, `BriefingPageRenderTests`,
  `FocusContainerWindowTests`, `PageLayoutTests`, `BoardCardLaunchMenuTests`.** Pass.
- [ ] **Step 6: Commit.** `feat(app): cross-references, context-note links, meeting prep and Board cards open on the stack`

### Task 11: Changelog, full run, compare with the prototype

Model tier: mechanical.

**Files:**
- Create: `apps/macos/changelog.d/daily-briefing-slice-2.changed.md`
- Create: `apps/macos/changelog.d/daily-briefing-slice-2.removed.md`

- [ ] **Step 1: Write `daily-briefing-slice-2.changed.md`:**

```markdown
- **An action item opens as a page** beside the sidebar, with a breadcrumb, Back (Esc) and previous and next (`Scout/ActionItems/`). The page has the summary and sub-bullets, the context note as written with its path and date, comments, Details, References, the notes it links to, and Done, Snooze, Copy and "Start an agent session" at the bottom. D, S and R mark done, snooze and reopen. On an earlier day the page is read only and offers "Open on today".
- **Action items in the List are rows**: title, summary, chips and quick actions on hover, and a click or Return opens the page. The View menu's density and fields apply to rows. Recently completed rows and Board cards open the page too.
- "Tell Claude what to do about this" is now "Start an agent session" among a row's quick actions.
- **A note opens as a read-only page** inside the Daily Briefing, with "Open in Knowledge Base" and "Open in Obsidian": a linked note, a note under References, a digest file and a meeting's prep note from the rail. A link to another action item's context note opens that action item's page.
- **The full Scout Digest is a page.** The rail card keeps its first three files and links to it with "Full digest".
- A `#TAG` cross-reference opens that action item's page.
```

- [ ] **Step 2: Write `daily-briefing-slice-2.removed.md`:**

```markdown
- **Action item cards no longer expand in place in the List** (`Scout/ActionItems/Views/`). The action item page holds what the expanded card showed. Workstreams rows still expand.
- The digest card's "Show all" is gone; "Full digest" opens the digest page.
```

- [ ] **Step 3: Check the fragments** from `plugin/engine` with the engine's venv (create it with
  `python3 -m venv .venv && .venv/bin/pip install -e .` if missing):
  `.venv/bin/python -m scout.scripts.changelog check`. Expected: no errors.
- [ ] **Step 4: Run the full suite as CI does** (the two commands in Global Constraints) and
  `apps/macos/scripts/check-coverage.sh`. All pass; coverage at or above `scripts/coverage-floor.txt`.
- [ ] **Step 5: Compare with the prototype** in a Debug build ("Scout Dev") against a vault, read only: rows
  (hover, cursor, select mode, compact), the item page today and on an earlier day, a done action item, a missing
  one, a linked note, a note that does not resolve, the digest page, Back to the list with the cursor and scroll
  where they were, ⌘1 from a page. List every difference in the PR notes; do not fix the ones this plan leaves
  alone.
- [ ] **Step 6: Commit.** `docs(app): changelog for the Daily Briefing pages`

## Decisions

1. A `#TAG` found anywhere in the displayed day opens the item page; scroll and highlight stay for Back and Reopen (controller, 2026-12-10).
2. One way to open a note from the Daily Briefing: note references, linked notes, digest rows and a meeting row's Prep link open on the stack as a read-only note page; non-note references open what they open today; a note under References stays out of Linked notes (controller, 2026-12-10).
3. "Start an agent session" is the typed-note flow on rows and on the item page; the item page keeps the launch menu as an icon (controller, 2026-12-10).
4. Space on the cursor row opens the page, like Return (controller, 2026-12-10).
5. The first note opened starts the knowledge-base scan; a link to another action item's context note opens that action item's page when its tag is in the displayed day, else falls back to Obsidian (controller, 2026-12-10).
6. Rows replace cards in the List; in-place expand goes there (owner, 2026-12-10).
7. The note page is read only in this slice; editing arrives in slice 3 (owner, 2026-12-10).
