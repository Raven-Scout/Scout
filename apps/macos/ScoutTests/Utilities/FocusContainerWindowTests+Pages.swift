import AppKit
import Combine
import SwiftUI
import Testing
import WebKit
@testable import Scout

/// What a probe page reports from outside the list under test.
@MainActor
private final class PageLog {
    var selection: String?
    var chipFocused = false
    var sidebarFocused = false
    /// Puts the keys on the sidebar, as when arriving from it.
    var focusSidebar: () -> Void = {}
    /// Clears the pick and lets the next one open the detail pane.
    var startOver: () -> Void = {}
}

/// The Schedules list as the page lays it out: a chip above, optionally a
/// sidebar list to its left (`sidebar`), and a detail pane beside it once a
/// schedule is picked (`paneWidth`), which narrows the list.
private struct SchedulesProbe: View {
    static let sidebarWidth: CGFloat = 140
    /// A fixed clock, so the list's order doesn't depend on when the test runs.
    static let now = Date(timeIntervalSince1970: 0)
    static let agenda = SchedulesAgenda.compose(slots: SmokeFixtures.slots, now: now)

    let log: PageLog
    var sidebar = false
    var paneWidth: CGFloat = 0
    @State private var selection: String?
    @State private var paneOpens = true
    @State private var page: String? = "Schedules"
    @FocusState private var chipFocused: Bool
    @FocusState private var sidebarFocused: Bool

    var body: some View {
        HStack(spacing: 0) {
            if sidebar {
                List(["Action Items", "Schedules"], id: \.self, selection: $page) { Text($0) }
                    .focused($sidebarFocused)
                    .frame(width: Self.sidebarWidth)
            }
            page_
        }
        .onAppear {
            log.focusSidebar = { sidebarFocused = true }
            log.startOver = { selection = nil; paneOpens = true }
        }
        .onChange(of: selection) { _, key in log.selection = key }
        .onChange(of: chipFocused) { _, focused in log.chipFocused = focused }
        .onChange(of: sidebarFocused) { _, focused in log.sidebarFocused = focused }
    }

    private var page_: some View {
        VStack(spacing: 0) {
            Button("Chip") {}.buttonStyle(.plainHit).focused($chipFocused).frame(height: 24)
            HStack(spacing: 0) {
                // The page's own list: one Tab stop and key handler around its rows.
                SchedulesList(agenda: Self.agenda, newDraftSlot: nil, selectedSlotKey: $selection, now: Self.now)
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                if paneWidth > 0, paneOpens, selection != nil {
                    Color.gray.frame(width: paneWidth)
                }
            }
        }
        .onAppear { if paneWidth > 0 { paneOpens = false } }
    }
}

/// Hand check, second pass: a click on a Schedules row gives the
/// list the keys, the list's Tab stop comes before its rows and is their only
/// one, and a click that opens the detail pane and narrows the list keeps the
/// focus on the list. Real clicks and keys into one in-process window.
extension FocusContainerWindowTests {
    func open<V: View>(_ view: V, width: CGFloat, height: CGFloat = 520) async throws -> NSWindow {
        let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: width, height: height),
                              styleMask: [.titled], backing: .buffered, defer: false)
        window.contentView = NSHostingView(rootView: view.frame(width: width, height: height))
        window.makeKeyAndOrderFront(nil)
        try await Task.sleep(for: .milliseconds(400))
        return window
    }

    func settle(_ ms: Int = 200) async throws { try await Task.sleep(for: .milliseconds(ms)) }

    /// The schedule after `key` in the order the arrow keys walk.
    private func after(_ key: String?) -> String? {
        let keys = SchedulesProbe.agenda.keys
        guard let key, let i = keys.firstIndex(of: key), i + 1 < keys.count else { return nil }
        return keys[i + 1]
    }

    /// What has the keys, for a failure message.
    private func responder(_ window: NSWindow) -> String {
        window.firstResponder.map { String(describing: type(of: $0)) } ?? "nothing"
    }

    /// Finds the first item down the list's first column (the first click
    /// that picks a schedule; a probe with a detail pane keeps it shut for
    /// this one), then starts over with the keys on the sidebar and nothing
    /// picked, and clicks that item again: the click under test.
    private func clickFirstItem(_ log: PageLog, in window: NSWindow) async throws -> String {
        let x = SchedulesProbe.sidebarWidth + 120
        let landed = try await WindowEvents.clickDown(x: x, fromTop: 40, in: window) { log.selection != nil }
        let top = try #require(landed, "no click picked a schedule")
        log.startOver()
        log.focusSidebar()
        try await settle(300)
        try #require(log.sidebarFocused && log.selection == nil, "the sidebar didn't take the keys")
        WindowEvents.click(atTop: top, x: x, in: window)
        try await settle(400)
        return try #require(log.selection, "the click didn't pick a schedule")
    }

    // MARK: Click → focus (runs everywhere)

    @Test("a click on a Schedules row gives the list the keys: ↓ then moves from the clicked item")
    func clickFocusesTheList() async throws {
        try await KeyWindowGate.run {
            let log = PageLog()
            let window = try await open(SchedulesProbe(log: log, sidebar: true),
                                        width: SchedulesProbe.sidebarWidth + 1000)
            defer { window.close() }
            let clicked = try await clickFirstItem(log, in: window)
            WindowEvents.press(WindowEvents.down, in: window)
            try await settle()
            #expect(log.selection == after(clicked),
                    "↓ after a click on \(clicked) did nothing; the keys are on \(responder(window))")
        }
    }

    @Test("a click that opens the detail pane and narrows the rows keeps the keys on the list, at the clicked row")
    func narrowingKeepsTheFocus() async throws {
        try await KeyWindowGate.run {
            let log = PageLog()
            // Wide enough for every column; too narrow for the description once the pane opens.
            let list = SchedulesRowLayout.minWidthWithDescription(scale: TextScale.shared.factor) + 40
            try #require(SchedulesRowLayout(scale: TextScale.shared.factor, available: list).showsDescription)
            try #require(!SchedulesRowLayout(scale: TextScale.shared.factor, available: list - 340).showsDescription)
            let window = try await open(SchedulesProbe(log: log, sidebar: true, paneWidth: 340),
                                        width: SchedulesProbe.sidebarWidth + list)
            defer { window.close() }
            let clicked = try await clickFirstItem(log, in: window)
            #expect(!log.chipFocused, "the focus left the list for the control above it")
            #expect(!log.sidebarFocused, "the sidebar kept the keys")
            WindowEvents.press(WindowEvents.down, in: window)
            try await settle()
            #expect(log.selection == after(clicked),
                    "↓ after the narrowing click did nothing; the keys are on \(responder(window))")
        }
    }

    // MARK: Tab order

    /// Tabs until the list's own stop, which ↓ shows by moving the selection.
    /// Returns how many stops Tab passed on the way that weren't the chip:
    /// items that are Tab stops of their own. Nil when it never got there.
    private func strayStopsBeforeTheList(_ log: PageLog, in window: NSWindow) async throws -> Int? {
        var stray = 0
        for _ in 0..<12 {
            WindowEvents.press(WindowEvents.tab, in: window)
            try await settle(150)
            if log.chipFocused { continue }
            let before = log.selection
            WindowEvents.press(WindowEvents.down, in: window)
            try await settle(150)
            if log.selection != before { return stray }
            stray += 1
        }
        return nil
    }

    @Test("Tab reaches the Schedules list's own stop with no item stop before it")
    func tabReachesTheListFirst() async throws {
        // Without Keyboard navigation only the list's own stop takes Tab, so
        // this holds by itself there; with it the chip and (before T4's second
        // pass) every row took Tab too, the first row before the list.
        try await KeyWindowGate.run {
            let log = PageLog()
            let window = try await open(SchedulesProbe(log: log), width: 1000)
            defer { window.close() }
            let stray = try await strayStopsBeforeTheList(log, in: window)
            #expect(stray == 0, "Tab stopped on \(stray.map(String.init) ?? "every") item(s) before the list")
        }
    }

    @Test("Keyboard navigation: Tab goes chip → the list's stop → back to the chip, never onto an item",
          .enabled(if: WindowEvents.keyboardNavigationOn, "needs Keyboard navigation on"))
    func tabCycle() async throws {
        try await KeyWindowGate.run {
            let log = PageLog()
            let window = try await open(SchedulesProbe(log: log), width: 1000)
            defer { window.close() }
            for _ in 0..<4 where !log.chipFocused {
                WindowEvents.press(WindowEvents.tab, in: window)
                try await settle(150)
            }
            try #require(log.chipFocused, "Tab never reached the chip")
            WindowEvents.press(WindowEvents.tab, in: window)
            try await settle(150)
            #expect(!log.chipFocused)
            WindowEvents.press(WindowEvents.down, in: window)
            try await settle(150)
            #expect(log.selection != nil, "the stop after the chip isn't the list's")
            // The list's stop is its items' only one: the next Tab wraps to the chip.
            WindowEvents.press(WindowEvents.tab, in: window)
            try await settle(150)
            #expect(log.chipFocused, "Tab stopped on an item after the list's own stop")
        }
    }

    // MARK: Action Items

    /// Distinct Tab stops in one row, once round.
    private func rowTabStops(_ task: ActionTask) async throws -> Int {
        let view = SmokeFixtures.row(task)
            .environment(\.openKBNote, StableAction { _ in })
            .padding(20)
        let window = try await open(view, width: 560, height: 420)
        defer { window.close() }
        var seen: Set<ObjectIdentifier> = []
        for _ in 0..<30 {
            WindowEvents.press(WindowEvents.tab, in: window)
            try await settle(100)
            if let responder = window.firstResponder { seen.insert(ObjectIdentifier(responder)) }
        }
        return seen.count
    }

    /// A row's ref chip is a summary, not a link: the page lists each reference as a link row. So a ref
    /// adds no Tab stop to the List (a card's chip was one).
    @Test("Keyboard navigation: a row's ref chip adds no Tab stop; the page lists the reference",
          .enabled(if: WindowEvents.keyboardNavigationOn, "needs Keyboard navigation on"))
    func aRefChipIsNoTabStop() async throws {
        try await KeyWindowGate.run {
            let body = "Check → [[projects/the-demo]] before Friday."
            let plain = try await rowTabStops(SmokeFixtures.task(subject: "Check the demo", body: body))
            let linked = try await rowTabStops(SmokeFixtures.task(
                subject: "Check the demo", body: body, deepLinks: [.entity(path: "projects/the-demo", label: nil)]))
            #expect(linked == plain, "a ref chip added \(linked - plain) Tab stops")
        }
    }

    /// Clicks the first row in its blank top padding: on the row's line, clear of every control. Not the
    /// summary text or a quick action. Not a scan either: a click that opens a menu runs its tracking loop
    /// on the main thread and never returns in a test.
    private func clickFirstRow(_ log: RowsLog, in window: NSWindow) async throws {
        let row = try #require(log.firstRow, "the first row never laid out")
        WindowEvents.click(atTop: row.minY + 5, x: row.midX, in: window)
        try await settle()
    }

    @Test("a click on a row while a field elsewhere has the keys gives the list the keys: ↓ then moves",
          .disabled("a synthetic click does not fire a row's SwiftUI tap gesture in this harness, in a scroll view or not; the click rule is covered by CardClickFocusTests and FreshPage's direct tap, and checked by hand"))
    func rowClickFocusesTheList() async throws {
        try await KeyWindowGate.run {
            let log = RowsLog()
            let window = try await open(RowsProbe(log: log), width: 560, height: 680)
            defer { window.close() }
            // The keys start on the field, as when arriving from the search.
            log.focusField()
            try await settle(300)
            try #require(log.fieldFocused && log.cursor == nil, "the field didn't take the keys")
            try await clickFirstRow(log, in: window)
            #expect(log.cursor == RowsProbe.tasks[0].id, "the click didn't make the row current")
            #expect(!log.fieldFocused, "the field kept the keys")
            WindowEvents.press(WindowEvents.down, in: window)
            try await settle()
            #expect(log.cursor == RowsProbe.tasks[1].id, "↓ after a click on the row did nothing")
        }
    }

    @Test("a click on a row while a text editor has the keys gives the list the keys",
          .disabled("a synthetic click does not fire a row's SwiftUI tap gesture in this harness, in a scroll view or not; the click rule is covered by CardClickFocusTests and FreshPage's direct tap, and checked by hand"))
    func rowClickTakesTheKeysFromAnEditor() async throws {
        // Review of #767: the click rule read only what held the keys once the
        // click was done, so a comment being written elsewhere kept them, the
        // row turned current with no ring, and ↓ moved the caret.
        try await KeyWindowGate.run {
            let log = RowsLog()
            let window = try await open(RowsProbe(log: log), width: 560, height: 680)
            defer { window.close() }
            log.focusEditor()
            try await settle(300)
            try #require(log.editorFocused, "the editor didn't take the keys")
            WindowEvents.type("draft", in: window)
            try await settle()
            try #require(log.editorText == "draft", "typing didn't reach the editor: \(log.editorText)")
            try await clickFirstRow(log, in: window)
            #expect(log.cursor == RowsProbe.tasks[0].id, "the click didn't make the row current")
            #expect(!log.editorFocused, "the editor kept the keys")
            WindowEvents.press(WindowEvents.down, in: window)
            try await settle()
            #expect(log.cursor == RowsProbe.tasks[1].id, "↓ after the click did nothing")
            #expect(log.editorText == "draft", "the click or ↓ changed the draft")
        }
    }
}

// MARK: - Pages over the Daily Briefing

extension FocusContainerWindowTests {
    private static let briefingDay =
        "# Day\n\n## 🔴 Urgent\n- [ ] [#XI7391] Reply to Priya\n- [ ] [#IOTA] Book the room\n"

    /// A vault whose today holds two action items, loaded.
    private func briefingVault() async throws -> SmokeVault {
        let vault = try SmokeVault()
        let today = ActionItemsDay.today()
        try Self.briefingDay.write(to: vault.state.actionItemsDirectory
            .appendingPathComponent("action-items-\(ActionItemsDay.stem(for: today)).md"),
                                   atomically: true, encoding: .utf8)
        await vault.state.actionItemsDocumentService.load(date: today)
        return vault
    }

    /// The real Daily Briefing, opened with `route` over its list.
    private func briefing(_ vault: SmokeVault, route: BriefingRoute) -> some View {
        ActionItemsView(scoutDirectory: vault.state.scoutDirectory,
                        actionItemsDirectory: vault.state.actionItemsDirectory, startingRoute: route)
            .environmentObject(vault.state.actionItemsDocumentService)
            .environmentObject(vault.state.actionItemsWriterBox)
            .environmentObject(vault.state.actionItemsEnvState)
            .environmentObject(vault.state.displayProfileService)
            .environmentObject(vault.state.vaultUndo)
            .environmentObject(vault.state.knowledgeBaseService)
    }

    /// The list's keys (its focus sink) or a text control: the header's search (a field, or its field
    /// editor), a row's agent prompt. With Keyboard navigation off these are all Tab reaches, so under a
    /// page none of them may. `pageEditor`: the page's own comment box, always open, which Tab may reach.
    private func listHolds(_ window: NSWindow, pageEditor: NSTextView? = nil) -> Bool {
        let responder = window.firstResponder
        if let pageEditor, responder === pageEditor { return false }
        return responder is DSFocusSinkView || responder is NSText || responder is NSTextField
    }

    @Test("an action item page over the Daily Briefing: Tab never reaches the list under it")
    func tabOnAPageNeverReachesTheList() async throws {
        try await KeyWindowGate.run {
            let vault = try await briefingVault()
            defer { vault.tearDown() }
            let key = ActionItemKey(tag: "XI7391", subject: "Reply to Priya", place: 0)
            let window = try await open(briefing(vault, route: .item(key)), width: 1100, height: 700)
            defer { window.close() }
            // The page holds the keys on its own sink as it opens; that one is the page's, not the list's.
            let pageSink = try #require(window.firstResponder as? DSFocusSinkView,
                                        "the page didn't take the keys: \(responder(window))")
            // The page's comment box is open from the start; find it by clicking into it, then hand the keys back.
            let pageEditor = try #require(try await focusCommentBox(in: window), "no comment box on the page")
            WindowEvents.press(Self.escape, in: window)
            try await settle()
            try #require(window.firstResponder === pageSink, "Esc didn't give the page its keys back")
            @MainActor func listHolds() -> Bool {
                window.firstResponder !== pageSink && self.listHolds(window, pageEditor: pageEditor)
            }
            var reached: [String] = []
            for press in 1...10 {
                WindowEvents.press(WindowEvents.tab, in: window)
                try await settle(150)
                if listHolds() { reached.append("Tab \(press): \(responder(window))") }
            }
            #expect(reached.isEmpty, "the list under the page took the keys:\n\(reached.joined(separator: "\n"))")
        }
    }

    @Test("Back from an action item page gives the list the keys, its cursor on that action item's row")
    func backPutsTheCursorOnTheRow() async throws {
        try await KeyWindowGate.run {
            let vault = try await briefingVault()
            defer { vault.tearDown() }
            let key = ActionItemKey(tag: "IOTA", subject: "Book the room", place: 0)
            let window = try await open(briefing(vault, route: .item(key)), width: 1100, height: 700)
            defer { window.close() }
            // The page holds the keys on its own sink; the list's is another.
            let pageSink = try #require(window.firstResponder as? DSFocusSinkView,
                                        "the page didn't take the keys: \(responder(window))")
            // Back is the first control of the breadcrumb row, at its left end.
            let landed = try await WindowEvents.clickDown(x: 60, fromTop: 4, step: 4, in: window) {
                window.firstResponder is DSFocusSinkView && window.firstResponder !== pageSink
            }
            #expect(landed != nil, "no click on Back gave the list the keys; they are on \(responder(window))")
            try await settle(400)
            let host = try #require(window.contentView)
            let nodes = await AccessibilityTree.nodes(in: host)
            let dump = nodes.map(\.description).joined(separator: "\n")
            func row(_ text: String) -> AccessibilityTree.Node? {
                nodes.first { $0.label.contains(text) || $0.value.contains(text) }
            }
            // The list holds the keys, so the ring is drawn on the cursor row and only there
            // (`KeyboardListNavigation.ringed` names one row): the cursor row is the one the title marks.
            #expect(window.firstResponder is DSFocusSinkView, "the keys are on \(responder(window))")
            #expect(row("Book the room")?.isSelected == true, "Book the room isn't the cursor row:\n\(dump)")
            #expect(row("Reply to Priya")?.isSelected == false, "Reply to Priya is the cursor row:\n\(dump)")
            #expect(!nodes.shows("Previous action item"), "the page is still up:\n\(dump)")
        }
    }
}

// MARK: - The action item page's keys

extension FocusContainerWindowTests {
    static let escape = ("\u{1b}", UInt16(53))
    private static let d = ("d", UInt16(2))
    private static let replyToPriya = ActionItemKey(tag: "XI7391", subject: "Reply to Priya", place: 0)

    /// Today's file with `text`, loaded, and a writer whose engine calls are only recorded.
    /// `today`: the day the file is written for; a test that also shows that day passes the same date as `now`.
    func pageVault(_ text: String = "# Day\n\n## 🔴 Urgent\n- [ ] [#XI7391] Reply to Priya\n- [ ] [#IOTA] Book the room\n",
                           today: Date = ActionItemsDay.today())
        async throws -> (SmokeVault, RecordingRunner, ActionItemsWriterBox) {
        let vault = try SmokeVault()
        try text.write(to: vault.state.actionItemsDirectory
            .appendingPathComponent("action-items-\(ActionItemsDay.stem(for: today)).md"),
                       atomically: true, encoding: .utf8)
        await vault.state.actionItemsDocumentService.load(date: today)
        let recorder = RecordingRunner()
        let writer = ActionItemsWriter(scoutctl: URL(fileURLWithPath: "/usr/local/bin/scoutctl"),
                                       actionItemsDirectory: vault.state.actionItemsDirectory,
                                       scoutDirectory: vault.root, runner: recorder, gitService: nil)
        let box = ActionItemsWriterBox(writer: writer, boardWriter: vault.state.actionItemsWriterBox.boardWriter)
        return (vault, recorder, box)
    }

    /// The Daily Briefing with `route` open, its writes recorded, and notes opening the way the window opens
    /// them (`MainWindowView`): on the Knowledge Base, through `AppState`.
    private func pageBriefing(_ vault: SmokeVault, _ box: ActionItemsWriterBox, route: BriefingRoute?,
                              startingOn: Date? = nil, now: @escaping () -> Date = { ActionItemsDay.today() })
        -> some View {
        ActionItemsView(scoutDirectory: vault.state.scoutDirectory,
                        actionItemsDirectory: vault.state.actionItemsDirectory, startingOn: startingOn,
                        startingRoute: route, now: now)
            .environmentObject(vault.state.actionItemsDocumentService)
            .environmentObject(box)
            .environmentObject(vault.state.actionItemsEnvState)
            .environmentObject(vault.state.displayProfileService)
            .environmentObject(vault.state.vaultUndo)
            .environmentObject(vault.state.knowledgeBaseService)
            .environmentObject(vault.state.knowledgeBaseWriterBox)
            .environment(\.openKBNote, StableAction { [state = vault.state] in state.requestOpenKBNote($0) })
    }

    /// As `pageBriefing`, with another sidebar page opening the way the window opens it (`MainWindowView`).
    private func pageBriefingOpeningPages(_ vault: SmokeVault, _ box: ActionItemsWriterBox, route: BriefingRoute?)
        -> some View {
        ActionItemsView(scoutDirectory: vault.state.scoutDirectory,
                        actionItemsDirectory: vault.state.actionItemsDirectory, startingRoute: route,
                        openPage: { [state = vault.state] in state.requestedSidebar = $0 })
            .environmentObject(vault.state.actionItemsDocumentService)
            .environmentObject(box)
            .environmentObject(vault.state.actionItemsEnvState)
            .environmentObject(vault.state.displayProfileService)
            .environmentObject(vault.state.vaultUndo)
            .environmentObject(vault.state.knowledgeBaseService)
            .environmentObject(vault.state.knowledgeBaseWriterBox)
            .environment(\.openKBNote, StableAction { [state = vault.state] in state.requestOpenKBNote($0) })
    }

    /// Clicks the middle of the first button whose name starts with `name`, found in the window's
    /// accessibility tree. False when there is none.
    func clickButton(_ name: String, in window: NSWindow) async throws -> Bool {
        try await clickNode(in: window) { $0.role == "AXButton" && $0.label.hasPrefix(name) }
    }

    /// Clicks the first node `matches` picks, `x` points in from its left edge (its middle when nil).
    func clickNode(in window: NSWindow, x: CGFloat? = nil,
                           _ matches: (AccessibilityTree.Node) -> Bool) async throws -> Bool {
        let host = try #require(window.contentView)
        let nodes = await AccessibilityTree.nodes(in: host)
        guard let node = nodes.first(where: matches), node.frame != .zero else {
            Issue.record("no such node:\n\(nodes.map { "\($0.description) \($0.frame)" }.joined(separator: "\n"))")
            return false
        }
        let point = window.convertPoint(fromScreen: NSPoint(x: x.map { node.frame.minX + $0 } ?? node.frame.midX,
                                                            y: node.frame.midY))
        WindowEvents.click(point, in: window)
        try await settle(400)
        return true
    }

    /// Puts the keys in the page's comment box, which is open from the start. Not by a click: in this
    /// harness a synthetic click reaches a SwiftUI `TextEditor`'s text view but does not make it first
    /// responder (one into selectable text does), so this does what the click does, by the text view the
    /// click would hit.
    private func focusCommentBox(in window: NSWindow) async throws -> NSTextView? {
        let host = try #require(window.contentView)
        let nodes = await AccessibilityTree.nodes(in: host)
        guard let node = nodes.first(where: { $0.role == "AXTextArea" }), node.frame != .zero else { return nil }
        let point = window.convertPoint(fromScreen: NSPoint(x: node.frame.midX, y: node.frame.midY))
        guard let text = host.hitTest(point) as? NSTextView,
              window.makeFirstResponder(text) else { return nil }
        try await settle(300)
        return window.firstResponder === text ? text : nil
    }

    private func markDoneCalls(_ recorder: RecordingRunner) async -> Int {
        await recorder.calls.filter { $0.arguments.contains("mark-done") }.count
    }

    @Test("D on an action item page marks it done")
    func dOnThePageMarksDone() async throws {
        try await KeyWindowGate.run {
            let (vault, recorder, box) = try await pageVault()
            defer { vault.tearDown() }
            let window = try await open(pageBriefing(vault, box, route: .item(Self.replyToPriya)),
                                        width: 1100, height: 700)
            defer { window.close() }
            WindowEvents.press(Self.d, in: window)
            var calls = 0
            for _ in 0..<20 {
                calls = await markDoneCalls(recorder)
                if calls > 0 { break }
                try await settle(100)
            }
            #expect(calls == 1, "D made \(calls) mark-done calls; the keys are on \(responder(window))")
        }
    }

    @Test("D in the page's comment box is text, not Done")
    func dInTheCommentBoxIsText() async throws {
        try await KeyWindowGate.run {
            let (vault, recorder, box) = try await pageVault()
            defer { vault.tearDown() }
            let window = try await open(pageBriefing(vault, box, route: .item(Self.replyToPriya)),
                                        width: 1100, height: 700)
            defer { window.close() }
            try #require(try await focusCommentBox(in: window) != nil, "no comment box on the page")
            WindowEvents.type("ad", in: window)
            try await settle(400)
            let editor = window.firstResponder as? NSTextView
            #expect(editor?.isFieldEditor == false && editor?.string.hasSuffix("d") == true,
                    "the keys aren't in the comment box: \(responder(window))")
            let calls = await markDoneCalls(recorder)
            #expect(calls == 0, "D in the comment box marked the action item done")
        }
    }

    @Test("Esc in the page's comment box gives the page its keys back and keeps the draft")
    func escInTheCommentBoxKeepsTheDraft() async throws {
        try await KeyWindowGate.run {
            let (vault, recorder, box) = try await pageVault()
            defer { vault.tearDown() }
            let window = try await open(pageBriefing(vault, box, route: .item(Self.replyToPriya)),
                                        width: 1100, height: 700)
            defer { window.close() }
            let pageSink = try #require(window.firstResponder as? DSFocusSinkView,
                                        "the page didn't take the keys: \(responder(window))")
            let editor = try #require(try await focusCommentBox(in: window), "no comment box on the page")
            WindowEvents.type("x", in: window)
            try await settle()
            WindowEvents.press(Self.escape, in: window)
            try await settle(400)
            let nodes = await AccessibilityTree.nodes(in: try #require(window.contentView))
            let dump = nodes.map(\.description).joined(separator: "\n")
            #expect(nodes.contains { $0.label == "Previous action item" }, "Esc closed the page:\n\(dump)")
            #expect(window.firstResponder === pageSink, "the keys are on \(responder(window))")
            #expect(editor.string == "x", "Esc changed the draft: \(editor.string)")
            // The page's own keys work again.
            WindowEvents.press(Self.d, in: window)
            var calls = 0
            for _ in 0..<20 {
                calls = await markDoneCalls(recorder)
                if calls > 0 { break }
                try await settle(100)
            }
            #expect(calls == 1, "D after Esc made \(calls) mark-done calls")
        }
    }

    @Test("Esc on an action item page gives the list the keys, its cursor on that action item's row")
    func escPutsTheCursorOnTheRow() async throws {
        try await KeyWindowGate.run {
            let (vault, _, box) = try await pageVault()
            defer { vault.tearDown() }
            let key = ActionItemKey(tag: "IOTA", subject: "Book the room", place: 0)
            let window = try await open(pageBriefing(vault, box, route: .item(key)), width: 1100, height: 700)
            defer { window.close() }
            WindowEvents.press(Self.escape, in: window)
            try await settle(600)
            let nodes = await AccessibilityTree.nodes(in: try #require(window.contentView))
            let dump = nodes.map(\.description).joined(separator: "\n")
            func row(_ text: String) -> AccessibilityTree.Node? {
                nodes.first { $0.label.contains(text) || $0.value.contains(text) }
            }
            #expect(!nodes.shows("Previous action item"), "Esc left the page up:\n\(dump)")
            #expect(window.firstResponder is DSFocusSinkView, "the keys are on \(responder(window))")
            #expect(row("Book the room")?.isSelected == true, "Book the room isn't the cursor row:\n\(dump)")
        }
    }

    private static let returnKey = ("\r", UInt16(36))

    @Test("Return on the cursor row opens its page; ⌘↵ on a cursor row still marks it done")
    func returnOnTheCursorRowOpensItsPage() async throws {
        try await KeyWindowGate.run {
            let (vault, recorder, box) = try await pageVault()
            defer { vault.tearDown() }
            let window = try await open(pageBriefing(vault, box, route: nil), width: 1100, height: 700)
            defer { window.close() }
            try #require(window.firstResponder is DSFocusSinkView, "the list didn't take the keys: \(responder(window))")
            @MainActor func nodes() async throws -> [AccessibilityTree.Node] {
                await AccessibilityTree.nodes(in: try #require(window.contentView))
            }
            // ↓ starts on the first row; the second ↓ is the second row.
            for _ in 0..<2 {
                WindowEvents.press(WindowEvents.down, in: window)
                try await settle(200)
            }
            var shown = try await nodes()
            try #require(shown.first { $0.label.contains("Book the room") || $0.value.contains("Book the room") }?.isSelected == true,
                         "Book the room isn't the cursor row:\n\(shown.map(\.description).joined(separator: "\n"))")
            WindowEvents.press(Self.returnKey, in: window)
            try await settle(500)
            shown = try await nodes()
            var dump = shown.map(\.description).joined(separator: "\n")
            #expect(shown.contains { $0.label == "Previous action item" }, "Return opened no page:\n\(dump)")
            #expect(shown.contains { $0.role == "AXStaticText" && $0.value.contains("Book the room") },
                    "the page isn't Book the room's:\n\(dump)")
            #expect(!shown.contains { $0.value.contains("Reply to Priya") || $0.label.contains("Reply to Priya") },
                    "the list shows under the page:\n\(dump)")
            // Back on the list, the cursor row is Book the room's; ⌘↵ marks it done, once. One Esc: it goes
            // Back whoever holds the keys, the list or the page.
            WindowEvents.press(Self.escape, in: window)
            try await settle(300)
            shown = try await nodes()
            dump = shown.map(\.description).joined(separator: "\n")
            try #require(!shown.contains { $0.label == "Previous action item" }, "Esc left the page up:\n\(dump)")
            WindowEvents.press(Self.returnKey, modifiers: .command, in: window)
            let calls = try await waitForMarkDone(recorder)
            #expect(calls == 1, "⌘↵ made \(calls) mark-done calls; the keys are on \(responder(window))")
            let call = await recorder.calls.first { $0.arguments.contains("mark-done") }
            #expect(call?.arguments.contains { $0.contains("IOTA") } == true,
                    "⌘↵ marked another action item done: \(String(describing: call?.arguments))")
        }
    }

    /// The page takes the keys a turn after it opens; an Esc in that turn reaches the list, which goes Back
    /// while a page is up.
    @Test("Esc pressed right after Return closes the page Return opened")
    func escRightAfterReturnGoesBack() async throws {
        try await KeyWindowGate.run {
            let (vault, _, box) = try await pageVault()
            defer { vault.tearDown() }
            let window = try await open(pageBriefing(vault, box, route: nil), width: 1100, height: 700)
            defer { window.close() }
            try #require(window.firstResponder is DSFocusSinkView, "the list didn't take the keys: \(responder(window))")
            for _ in 0..<2 {
                WindowEvents.press(WindowEvents.down, in: window)
                try await settle(200)
            }
            WindowEvents.press(Self.returnKey, in: window)
            try await settle(1)
            WindowEvents.press(Self.escape, in: window)
            try await settle(600)
            let shown = await AccessibilityTree.nodes(in: try #require(window.contentView))
            let dump = shown.map(\.description).joined(separator: "\n")
            #expect(!shown.contains { $0.label == "Previous action item" }, "the Esc was lost, the page is up:\n\(dump)")
            #expect(window.firstResponder is DSFocusSinkView, "the keys are on \(responder(window))")
            #expect(shown.first { $0.label.contains("Book the room") || $0.value.contains("Book the room") }?.isSelected == true,
                    "Book the room isn't the cursor row:\n\(dump)")
        }
    }

    @Test("at the minimum window the item page's bar and the Undo toast end above the status bar")
    func theItemPageBarClearsTheStatusBar() async throws {
        try await KeyWindowGate.run {
            let (vault, _, _) = try await pageVault()
            defer { vault.tearDown() }
            // The window as the app builds it: the status bar is the split view's bottom inset.
            var inherited: [CGFloat] = []
            let main = MainWindowView(initialSelection: .actionItems, inheritedInsetProbe: { inherited.append($0) })
                .environmentObject(vault.state)
                .environmentObject(vault.updates)
            let window = try await open(main, width: MainWindowSize.minWidth, height: MainWindowSize.minHeight)
            defer { window.close() }
            try await settle(600)
            // The row's chevron: a synthetic click reaches a Button in the list, not a tap gesture.
            try #require(try await clickButton("Open action item", in: window), "no row to open")
            var shown: [AccessibilityTree.Node] = []
            for _ in 0..<20 {
                shown = await AccessibilityTree.nodes(in: try #require(window.contentView))
                if shown.contains(where: { $0.label == "Previous action item" }) { break }
                try await settle(100)
            }
            let dump = shown.map { "\($0.description) \($0.frame)" }.joined(separator: "\n")
            try #require(shown.contains { $0.label == "Previous action item" }, "no page opened:\n\(dump)")
            // The page's Done, in its bar: the last "Done" button (the list's status filter has one too, and the
            // list is gone under the page, but the bar is the lowest either way).
            let done = try #require(shown.filter { $0.role == "AXButton" && $0.label == "Done" }
                                        .min { $0.frame.minY < $1.frame.minY }, "no Done on the page:\n\(dump)")
            let status = try #require(shown.element("status-bar"), "no status bar:\n\(dump)")
            // Screen coordinates, y up: Done's bottom edge is at or above the strip's top edge.
            #expect(done.frame.minY >= status.frame.maxY - 0.5,
                    "Done \(done.frame) runs under the status bar \(status.frame):\n\(dump)")
            // macOS 26 does not pass the split view's bottom inset (the status bar) to the detail column, so
            // the column clears the strip by its whole height (`statusBarClearance`). If a macOS release
            // starts passing it, this says so: the clearance then shrinks by it, and the window should be
            // looked at again.
            #expect(!inherited.isEmpty && inherited.allSatisfy { $0 == 0 },
                    "the detail column now inherits a bottom inset: \(inherited)")
            // The Undo toast, after a write, clears the strip too: its capsule (the Undo button and 9 pt of
            // padding under it) ends at or above the strip's top edge.
            vault.state.vaultUndo.register(UndoStep(actionName: "Mark Done", undo: {}, redo: {}), with: nil) {}
            var undo: AccessibilityTree.Node?
            for _ in 0..<20 {
                shown = await AccessibilityTree.nodes(in: try #require(window.contentView))
                undo = shown.first { $0.role == "AXButton" && $0.label == "Undo" && $0.frame != .zero }
                if undo != nil { break }
                try await settle(100)
            }
            // Where it rests, after its slide in from the bottom.
            try await settle(400)
            shown = await AccessibilityTree.nodes(in: try #require(window.contentView))
            undo = shown.first { $0.role == "AXButton" && $0.label == "Undo" && $0.frame != .zero }
            let toast = try #require(undo, "no Undo toast:\n\(shown.map { "\($0.description) \($0.frame)" }.joined(separator: "\n"))")
            #expect(toast.frame.minY - 9 >= status.frame.maxY - 0.5,
                    "the Undo toast \(toast.frame) runs under the status bar \(status.frame)")
            // The crumbs run root › section › page from the left, no gap after the root.
            let back = try #require(shown.first { $0.role == "AXButton" && $0.label == "Back" }, "no Back:\n\(dump)")
            let onRow = shown.filter { abs($0.frame.midY - back.frame.midY) < 6 }
            let root = try #require(onRow.first { $0.role == "AXButton" && $0.label == "Daily Briefing" },
                                    "no root crumb:\n\(dump)")
            let section = try #require(onRow.first { $0.label == "Urgent" || $0.value == "Urgent" },
                                       "no section crumb:\n\(dump)")
            #expect(section.frame.minX - root.frame.maxX < 40,
                    "a gap after the root crumb: \(root.frame) then \(section.frame)")
        }
    }

    /// Like the meeting-editing window helper, send through NSApp so the outside-click monitor sees it.
    private func rowAgentAppClick(_ point: NSPoint, in window: NSWindow) {
        func event(_ type: NSEvent.EventType) -> NSEvent? {
            NSEvent.mouseEvent(with: type, location: point, modifierFlags: [],
                               timestamp: ProcessInfo.processInfo.systemUptime, windowNumber: window.windowNumber,
                               context: nil, eventNumber: 0, clickCount: 1,
                               pressure: type == .leftMouseDown ? 1 : 0)
        }
        guard let down = event(.leftMouseDown), let up = event(.leftMouseUp) else { return }
        NSApp.postEvent(up, atStart: false)
        NSApp.sendEvent(down)
        if let queued = NSApp.nextEvent(matching: .leftMouseUp, until: .distantPast, inMode: .default, dequeue: true) {
            NSApp.sendEvent(queued)
        }
    }

    @Test("the floating row prompt takes text focus and Escape closes it")
    func rowAgentTakesFocusAndEscapeClosesIt() async throws {
        try await KeyWindowGate.run {
            let log = RowAgentTestLog()
            let window = try await open(RowAgentTestProbe(log: log), width: 900, height: 420)
            defer { window.close() }
            try #require(try await clickButton("Start an agent session", in: window))
            let editor = try #require(window.firstResponder as? NSTextView, "opening did not focus the prompt")
            WindowEvents.type("d", in: window)
            try await settle()
            #expect(editor.string == "d")
            #expect(log.openedPage == nil)
            WindowEvents.press(Self.escape, in: window)
            try await settle()
            let shown = await AccessibilityTree.nodes(in: try #require(window.contentView))
            #expect(!shown.contains { $0.role == "AXTextField" })
            #expect(shown.element("briefing-row-agent-bar") == nil)
        }
    }

    @Test("clicking row bar padding keeps Escape in the prompt and restores both row chevrons")
    func rowAgentPaddingKeepsPromptFocusAndEscape() async throws {
        try await KeyWindowGate.run {
            let (vault, _, box) = try await pageVault()
            defer { vault.tearDown() }
            let window = try await open(pageBriefing(vault, box, route: nil), width: 1100, height: 700)
            defer { window.close() }
            WindowEvents.press(WindowEvents.down, in: window)
            try await settle(300)
            let host = try #require(window.contentView)
            let before = await AccessibilityTree.nodes(in: host)
            let chevrons = before.filter {
                $0.role == "AXButton" && $0.label.hasPrefix("Open action item: ")
            }.map(\.label)
            try #require(chevrons == ["Open action item: Reply to Priya", "Open action item: Book the room"])
            // Exercise the existing failing test's gap beside the field and the bar's outer padding.
            for besideField in [true, false] {
                try #require(try await clickButton("Start an agent session", in: window))
                let shown = await AccessibilityTree.nodes(in: host)
                let field = try #require(shown.element("briefing-row-agent-prompt"))
                let bar = try #require(shown.element("briefing-row-agent-bar"))
                let point = CGPoint(x: besideField ? field.frame.minX - 6 : bar.frame.minX + 4,
                                    y: field.frame.midY)
                WindowEvents.click(window.convertPoint(fromScreen: point), in: window)
                try await settle(300)
                #expect(window.firstResponder is NSTextView, "bar padding gave the prompt's keys away")
                WindowEvents.press(Self.escape, in: window)
                try await settle(300)
                let closed = await AccessibilityTree.nodes(in: host)
                #expect(closed.element("briefing-row-agent-bar") == nil)
                #expect(closed.element("briefing-row-agent-prompt") == nil)
                #expect(!closed.shows("Previous action item"))
                #expect(closed.filter {
                    $0.role == "AXButton" && $0.label.hasPrefix("Open action item: ")
                }.map(\.label) == chevrons)
            }
        }
    }

    @Test("Escape after clicking either row bar gives the list the keys with the clicked row current")
    func mouseOpenedRowBarsReturnFocusToTheList() async throws {
        try await KeyWindowGate.run {
            let (vault, _, box) = try await pageVault()
            defer { vault.tearDown() }
            let window = try await open(pageBriefing(vault, box, route: nil), width: 1100, height: 700)
            defer { window.close() }
            let host = try #require(window.contentView)
            let list = try #require(window.firstResponder as? DSFocusSinkView)
            WindowEvents.press(WindowEvents.down, in: window)
            try await settle(300)
            for label in ["Start an agent session", "Comment"] {
                try #require(try await clickButton(label, in: window))
                try #require(window.firstResponder is NSTextView)
                WindowEvents.press(Self.escape, in: window)
                let closed = await AccessibilityTree.nodes(in: host)
                #expect(window.firstResponder === list, "\(label) left focus on \(responder(window))")
                #expect(closed.contains {
                    $0.isSelected && ($0.label == "Reply to Priya" || $0.value == "Reply to Priya")
                })
            }
        }
    }

    @Test("Escape returns focus to the row's agent launcher, where Space opens it again",
          .enabled(if: WindowEvents.keyboardNavigationOn, "needs Keyboard navigation on"))
    func rowAgentReturnsFocusToItsLauncher() async throws {
        try await KeyWindowGate.run {
            let log = RowAgentTestLog()
            let window = try await open(RowAgentTestProbe(log: log, liveActions: false), width: 900, height: 420)
            defer { window.close() }
            let host = try #require(window.contentView)
            try #require(await AccessibilityTree.press("briefing-row-agent-\(RowAgentTestProbe.tasks[0].id)", in: host))
            try await settle(300)
            WindowEvents.press(Self.escape, in: window)
            try await settle(300)
            WindowEvents.press((" ", UInt16(49)), in: window)
            try await settle(300)
            let shown = await AccessibilityTree.nodes(in: try #require(window.contentView))
            #expect(shown.shows("#XI7391"))
            #expect(shown.filter { $0.role == "AXTextField" }.count == 1)
            #expect(window.firstResponder is NSTextView)
        }
    }

    @Test("opening another row's agent bar replaces the first without moving either row")
    func anotherRowAgentReplacesTheFirst() async throws {
        try await KeyWindowGate.run {
            let log = RowAgentTestLog()
            let window = try await open(RowAgentTestProbe(log: log), width: 900, height: 420)
            defer { window.close() }
            let before = log.frames
            try #require(before.count == 2)
            try #require(try await clickButton("Start an agent session", in: window))
            let host = try #require(window.contentView)
            var shown = await AccessibilityTree.nodes(in: host)
            try #require(shown.shows("#XI7391"))
            // VoiceOver can open a row even if the floating surface covers its pointer target.
            try #require(await AccessibilityTree.press("briefing-row-agent-\(RowAgentTestProbe.tasks[1].id)", in: host))
            try await settle(300)
            shown = await AccessibilityTree.nodes(in: host)
            #expect(shown.shows("#IOTA"))
            #expect(!shown.shows("#XI7391"))
            #expect(shown.filter { $0.role == "AXTextField" }.count == 1)
            #expect(shown.filter { $0.identifier == "briefing-row-agent-bar" }.count == 1)
            #expect(log.frames == before)
            #expect(window.firstResponder is NSTextView)
        }
    }

    @Test("Comment and the agent replace each other on the same row and across rows")
    func rowBarsReplaceEachOther() async throws {
        try await KeyWindowGate.run {
            let log = RowAgentTestLog()
            let window = try await open(RowAgentTestProbe(log: log), width: 900, height: 420)
            defer { window.close() }
            let host = try #require(window.contentView)
            let before = log.frames
            try #require(before.count == 2)
            try #require(try await clickButton("Start an agent session", in: window))
            var shown = await AccessibilityTree.nodes(in: host)
            let agent = try #require(shown.element("briefing-row-agent-bar"))
            let first = RowAgentTestProbe.tasks[0].id
            try #require(await AccessibilityTree.press("briefing-row-comment-\(first)", in: host))
            shown = await AccessibilityTree.nodes(in: host)
            let comment = try #require(shown.element("briefing-row-comment-bar"))
            #expect(comment.frame.width > 0 && comment.frame.width == agent.frame.width)
            #expect(shown.element("briefing-row-agent-bar") == nil)
            #expect(shown.filter { $0.role == "AXTextField" }.count == 1)
            #expect(log.frames == before)
            #expect(window.firstResponder is NSTextView)
            let second = RowAgentTestProbe.tasks[1].id
            try #require(await AccessibilityTree.press("briefing-row-agent-\(second)", in: host))
            shown = await AccessibilityTree.nodes(in: host)
            #expect(shown.shows("#IOTA"))
            #expect(shown.element("briefing-row-comment-bar") == nil)
            #expect(shown.filter { $0.role == "AXTextField" }.count == 1)
            #expect(log.frames == before)
            #expect(log.openedPage == nil)
            #expect(log.writes.isEmpty)
        }
    }

    @Test("Opening a row bar preserves the space occupied by an earlier write error")
    func rowBarsPreserveFramesAfterAWriteError() async throws {
        try await KeyWindowGate.run {
            let log = RowAgentTestLog()
            let error = ActionItemsWriterError.stale(file: "action-items-2026-12-11.md")
            log.writeError = error
            let window = try await open(RowAgentTestProbe(log: log), width: 900, height: 420)
            defer { window.close() }
            let host = try #require(window.contentView)
            try #require(try await clickButton("Mark done: Reply to Priya", in: window))
            let failed = await AccessibilityTree.nodes(in: host)
            let problem = WriteProblem.from(error, action: "save that change")
            try #require(failed.shows("\(problem.title). \(problem.message)"))
            let before = log.frames
            try #require(before.count == 2)
            for label in ["Comment", "Start an agent session"] {
                try #require(try await clickButton(label, in: window))
                try #require(window.firstResponder is NSTextView)
                #expect(log.frames == before)
                WindowEvents.press(Self.escape, in: window)
                try await settle(300)
                #expect(log.frames == before)
            }
        }
    }

    @Test("Escape keeps each action item's own comment draft")
    func rowCommentDraftsSurviveEscape() async throws {
        try await KeyWindowGate.run {
            let log = RowAgentTestLog()
            let window = try await open(RowAgentTestProbe(log: log), width: 900, height: 420)
            defer { window.close() }
            let host = try #require(window.contentView)
            for (index, note, firstVisit) in [(0, "Ask Sam", true), (1, "Ask Priya", true),
                                             (0, "Ask Sam", false), (1, "Ask Priya", false)] {
                let id = RowAgentTestProbe.tasks[index].id
                try #require(await AccessibilityTree.press("briefing-row-comment-\(id)", in: host))
                try await settle(300)
                try await waitForTextEditor(in: window)
                let editor = try #require(window.firstResponder as? NSTextView)
                if firstVisit {
                    #expect(editor.string.isEmpty)
                    WindowEvents.type(note, in: window)
                    try await settle()
                }
                #expect(editor.string == note)
                WindowEvents.press(Self.escape, in: window)
                let closed = await AccessibilityTree.nodes(in: host)
                #expect(closed.element("briefing-row-comment-bar") == nil)
            }
            #expect(log.writes.isEmpty)
            #expect(log.openedPage == nil)
        }
    }

    /// A VoiceOver press makes a resting row's launcher live. With Keyboard navigation, reopen
    /// from that button by key so the send tests exercise keyboard focus return after submission.
    private func openRowBarForSend(_ identifier: String, key: (String, UInt16), in window: NSWindow) async throws {
        let host = try #require(window.contentView)
        try #require(await AccessibilityTree.press(identifier, in: host))
        try await settle(300)
        guard WindowEvents.keyboardNavigationOn else { return }
        try await waitForTextEditor(in: window)
        WindowEvents.press(Self.escape, in: window)
        try await settle(300)
        WindowEvents.press(key, in: window)
        try await settle(300)
        try await waitForTextEditor(in: window)
    }

    /// The bar's field takes the keys a turn or more after it opens; on a loaded runner, several. Waits up to
    /// 5 s for it, then requires it.
    private func waitForTextEditor(in window: NSWindow) async throws {
        for _ in 0..<50 where !(window.firstResponder is NSTextView) { try await settle(100) }
        try #require(window.firstResponder is NSTextView)
    }

    @Test("Return submits one signed comment and restores the launcher with a cleared draft")
    func rowCommentSendsThroughTheRowWriter() async throws {
        try await KeyWindowGate.run {
            let defaults = UserDefaults.standard
            let key = CommentAuthor.defaultsKey
            let previous = defaults.object(forKey: key)
            defaults.set("Alex", forKey: key)
            defer {
                if let previous { defaults.set(previous, forKey: key) }
                else { defaults.removeObject(forKey: key) }
            }
            let log = RowAgentTestLog()
            let window = try await open(RowAgentTestProbe(log: log, liveActions: false), width: 900, height: 420)
            defer { window.close() }
            let host = try #require(window.contentView)
            let launcher = "briefing-row-comment-\(RowAgentTestProbe.tasks[0].id)"
            try await openRowBarForSend(launcher, key: Self.returnKey, in: window)
            try #require(window.firstResponder is NSTextView)
            WindowEvents.type(" Ask Sam ", in: window)
            try await settle()
            WindowEvents.press(Self.returnKey, in: window)
            var shown = await AccessibilityTree.nodes(in: host)
            try #require(log.writes.count == 1)
            guard case .addComment(let subject, let prefix, let text, let author) = log.writes[0] else {
                Issue.record("Expected an addComment write")
                return
            }
            #expect(subject == "Reply to Priya")
            #expect(prefix == "XI7391")
            #expect(text == "Ask Sam")
            #expect(author == "Alex")
            #expect(shown.element("briefing-row-comment-bar") == nil)
            #expect(log.openedPage == nil)
            if WindowEvents.keyboardNavigationOn {
                WindowEvents.press((" ", UInt16(49)), in: window)
            } else {
                try #require(await AccessibilityTree.press(launcher, in: host))
            }
            shown = await AccessibilityTree.nodes(in: host)
            #expect(shown.element("briefing-row-comment-field") != nil)
            #expect(shown.element("briefing-row-comment-send")?.isEnabled == false)
            #expect((window.firstResponder as? NSTextView)?.string == "")
        }
    }

    @Test("Blank comments cannot be sent by Return or the Comment button")
    func blankRowCommentDoesNotWrite() async throws {
        try await KeyWindowGate.run {
            let log = RowAgentTestLog()
            let window = try await open(RowAgentTestProbe(log: log), width: 900, height: 420)
            defer { window.close() }
            let host = try #require(window.contentView)
            try #require(try await clickButton("Comment", in: window))
            var shown = await AccessibilityTree.nodes(in: host)
            #expect(shown.element("briefing-row-comment-send")?.isEnabled == false)
            let editor = try #require(window.firstResponder as? NSTextView)
            WindowEvents.type("   ", in: window)
            shown = await AccessibilityTree.nodes(in: host)
            #expect(editor.string == "   ")
            #expect(shown.element("briefing-row-comment-send")?.isEnabled == false)
            WindowEvents.press(Self.returnKey, in: window)
            shown = await AccessibilityTree.nodes(in: host)
            #expect(shown.element("briefing-row-comment-bar") != nil)
            #expect(log.writes.isEmpty)
            #expect(log.openedPage == nil)
        }
    }

    @Test("A failed row comment keeps its draft and shows the page's error without moving rows")
    func rowCommentFailureKeepsTheDraft() async throws {
        try await KeyWindowGate.run {
            let log = RowAgentTestLog()
            let error = ActionItemsWriterError.stale(file: "action-items-2026-12-11.md")
            log.writeError = error
            let window = try await open(RowAgentTestProbe(log: log), width: 900, height: 420)
            defer { window.close() }
            let host = try #require(window.contentView)
            let before = log.frames
            try #require(try await clickButton("Comment", in: window))
            WindowEvents.type("Ask Priya", in: window)
            try #require(await AccessibilityTree.press("briefing-row-comment-send", in: host))
            let shown = await AccessibilityTree.nodes(in: host)
            let problem = WriteProblem.from(error, action: "save that change")
            #expect(shown.shows("\(problem.title). \(problem.message)"))
            #expect(shown.element("briefing-row-comment-field")?.value == "Ask Priya")
            #expect(shown.element("briefing-row-comment-send")?.isEnabled == true)
            #expect(log.frames == before)
            #expect(log.writes.count == 1)
            log.writeError = nil
            try #require(await AccessibilityTree.press("briefing-row-comment-send", in: host))
            let closed = await AccessibilityTree.nodes(in: host)
            #expect(closed.element("briefing-row-comment-bar") == nil)
            #expect(log.writes.count == 2)
        }
    }

    @Test("an outside click dismisses the row bar and still activates the clicked row control")
    func aRowAgentOutsideClickPassesThrough() async throws {
        try await KeyWindowGate.run {
            let log = RowAgentTestLog()
            let window = try await open(RowAgentTestProbe(log: log), width: 900, height: 420)
            defer { window.close() }
            try #require(try await clickButton("Start an agent session", in: window))
            let host = try #require(window.contentView)
            var shown = await AccessibilityTree.nodes(in: host)
            let bar = try #require(shown.element("briefing-row-agent-bar"))
            // Inside padding is part of the bar, and must neither dismiss nor open the row below.
            rowAgentAppClick(window.convertPoint(fromScreen: NSPoint(x: bar.frame.minX + 4, y: bar.frame.midY)),
                             in: window)
            try await settle()
            shown = await AccessibilityTree.nodes(in: host)
            #expect(shown.contains { $0.role == "AXTextField" })
            #expect(log.openedPage == nil)
            let chevron = try #require(shown.first {
                $0.role == "AXButton" && $0.label == "Open action item: Reply to Priya"
            })
            rowAgentAppClick(window.convertPoint(fromScreen: NSPoint(x: chevron.frame.midX, y: chevron.frame.midY)),
                             in: window)
            try await settle(300)
            shown = await AccessibilityTree.nodes(in: host)
            #expect(log.openedPage == RowAgentTestProbe.tasks[0].id)
            #expect(!shown.contains { $0.role == "AXTextField" })
        }
    }

    @Test("Start closes the floating bar before the sender finishes and cannot close a later bar")
    func rowAgentStartClosesImmediately() async throws {
        try await KeyWindowGate.run {
            let defaults = UserDefaults.standard
            let key = "briefingAgentLauncher"
            let previous = defaults.object(forKey: key)
            defaults.set("session", forKey: key)
            defer {
                if let previous { defaults.set(previous, forKey: key) }
                else { defaults.removeObject(forKey: key) }
            }
            let vault = try SmokeVault()
            defer { vault.tearDown() }
            let log = RowAgentTestLog()
            var sent: [String] = []
            var finish: CheckedContinuation<String, Never>?
            defer { finish?.resume(returning: "Sent to Claude") }
            let window = try await open(RowAgentTestProbe(log: log, scoutDirectory: vault.root, liveActions: false)
                .environment(\.promptSender, { prompt, _, _, _ in
                    sent.append(prompt)
                    return await withCheckedContinuation { finish = $0 }
                }), width: 900, height: 420)
            defer { window.close() }
            let launcher = "briefing-row-agent-\(RowAgentTestProbe.tasks[0].id)"
            try await openRowBarForSend(launcher, key: (" ", UInt16(49)), in: window)
            let host = try #require(window.contentView)
            try #require(await AccessibilityTree.press("briefing-agent-start", in: host))
            try await settle(200)
            var shown = await AccessibilityTree.nodes(in: host)
            #expect(sent.count == 1)
            #expect(sent.first?.contains("Reply to Priya") == true)
            #expect(finish != nil, "the launch must still be pending")
            #expect(!shown.contains { $0.role == "AXTextField" })
            if WindowEvents.keyboardNavigationOn {
                WindowEvents.press((" ", UInt16(49)), in: window)
                try await settle(300)
                shown = await AccessibilityTree.nodes(in: host)
                #expect(shown.shows("#XI7391"), "Start did not return focus to its launcher")
            }
            try #require(await AccessibilityTree.press("briefing-row-agent-\(RowAgentTestProbe.tasks[1].id)", in: host))
            try await settle(200)
            finish?.resume(returning: "Sent to Claude")
            finish = nil
            try await settle(300)
            shown = await AccessibilityTree.nodes(in: host)
            #expect(shown.shows("#IOTA"))
            #expect(shown.filter { $0.role == "AXTextField" }.count == 1)
        }
    }

    @Test("the row bar's outside-click catcher is confined to the list viewport")
    func rowAgentIgnoresClicksOutsideTheListViewport() async throws {
        try await KeyWindowGate.run {
            let log = RowAgentTestLog()
            var headerClicks = 0
            let view = VStack(spacing: 0) {
                Button("Outside the list") { headerClicks += 1 }
                    .buttonStyle(.dsSecondary)
                    .frame(height: 40)
                RowAgentTestProbe(log: log)
            }
            let window = try await open(view, width: 900, height: 460)
            defer { window.close() }
            try #require(try await clickButton("Start an agent session", in: window))
            let host = try #require(window.contentView)
            let shown = await AccessibilityTree.nodes(in: host)
            let header = try #require(shown.first { $0.role == "AXButton" && $0.label == "Outside the list" })
            rowAgentAppClick(window.convertPoint(fromScreen: CGPoint(x: header.frame.midX, y: header.frame.midY)),
                             in: window)
            try await settle(300)
            let after = await AccessibilityTree.nodes(in: host)
            #expect(headerClicks == 1)
            #expect(after.element("briefing-row-agent-bar") != nil)
            #expect(after.contains { $0.role == "AXTextField" })
        }
    }

    @Test("a page pushed over an open row bar closes it and keeps its clicks and keys")
    func aPushedPageClosesTheRowBarWithoutLosingItsKeys() async throws {
        try await KeyWindowGate.run {
            let (vault, _, box) = try await pageVault()
            defer { vault.tearDown() }
            let window = try await open(pageBriefing(vault, box, route: nil), width: 1100, height: 700)
            defer { window.close() }
            WindowEvents.press(WindowEvents.down, in: window)
            try await settle(300)
            try #require(try await clickButton("Start an agent session", in: window))
            try #require(window.firstResponder is NSTextView)
            // This chevron sits above the bar. The page push itself must remove the bar, even when the
            // test's window-dispatched click bypasses NSApp's outside-click monitor.
            try #require(try await clickButton("Open action item: Reply to Priya", in: window))
            try await settle(300)
            let host = try #require(window.contentView)
            var shown = await AccessibilityTree.nodes(in: host)
            try #require(shown.contains { $0.label == "Previous action item" })
            #expect(shown.element("briefing-row-agent-bar") == nil)
            #expect(!shown.contains { $0.role == "AXTextField" })
            #expect(window.firstResponder is DSFocusSinkView)
            // A page control must still accept clicks after the row's deferred focus return has run.
            try #require(try await clickButton("Next action item", in: window))
            shown = await AccessibilityTree.nodes(in: host)
            #expect(shown.contains { $0.role == "AXHeading" && $0.label == "Book the room" })
            WindowEvents.press(Self.escape, in: window)
            try await settle(400)
            shown = await AccessibilityTree.nodes(in: host)
            #expect(!shown.contains { $0.label == "Previous action item" })
            #expect(shown.element("briefing-row-agent-bar") == nil)
            #expect(window.firstResponder is DSFocusSinkView)
            #expect(shown.contains {
                $0.isSelected && $0.role != "AXButton" && ($0.label == "Book the room" || $0.value == "Book the room")
            })
        }
    }

    @Test("a row bar at the scroll viewport bottom flips above and remains fully visible")
    func rowAgentAtTheBottomFlipsAbove() async throws {
        try await KeyWindowGate.run {
            let log = RowAgentTestLog()
            let window = try await open(RowAgentTestProbe(log: log, topInset: 800), width: 900, height: 240)
            defer { window.close() }
            log.scrollToBottom()
            try await settle(300)
            log.open(RowAgentTestProbe.tasks[1].id)
            try await settle(300)
            let host = try #require(window.contentView)
            let shown = await AccessibilityTree.nodes(in: host)
            let bar = try #require(shown.element("briefing-row-agent-bar"))
            let launcher = try #require(shown.last { $0.role == "AXButton" && $0.label == "Start an agent session" })
            let viewport = window.convertToScreen(host.convert(host.bounds, to: nil))
            #expect(bar.frame.width > 0 && bar.frame.height > 0)
            #expect(viewport.contains(bar.frame))
            #expect(abs(bar.frame.minY - launcher.frame.maxY - 6) < 1)
            #expect(shown.contains { $0.role == "AXTextField" })
            #expect(shown.contains { $0.role == "AXButton" && $0.label == "Start" })
        }
    }

    @Test func escapeClosesTheRowBarEvenAfterScrollingPastIt() async throws {
        try await KeyWindowGate.run {
            let log = RowAgentTestLog()
            let window = try await open(RowAgentTestProbe(log: log, bottomInset: 800), width: 900, height: 420)
            defer { window.close() }
            let host = try #require(window.contentView)
            let id = RowAgentTestProbe.tasks[0].id
            log.open(id)
            try await settle(300)
            let shown = await AccessibilityTree.nodes(in: host)
            try #require(shown.element("briefing-row-agent-bar") != nil)
            log.scrollPastRows()
            try await settle(300)
            let frame = try #require(log.frames[id])
            try #require(frame.maxY < 0)
            let event = try #require(NSEvent.keyEvent(with: .keyDown, location: .zero, modifierFlags: [],
                timestamp: ProcessInfo.processInfo.systemUptime, windowNumber: window.windowNumber, context: nil,
                characters: Self.escape.0, charactersIgnoringModifiers: Self.escape.0, isARepeat: false, keyCode: Self.escape.1))
            _ = window.performKeyEquivalent(with: event)
            try await settle()
            log.scrollToTop()
            try await settle(300)
            let returned = await AccessibilityTree.nodes(in: host)
            #expect(returned.element("briefing-row-agent-bar") == nil)
            let returnedFrame = try #require(log.frames[id])
            #expect(returnedFrame.maxY > 0)
        }
    }

    @Test("scrolling moves the open row bar by the same distance as its quick actions")
    func rowAgentFollowsItsRowWhileScrolling() async throws {
        try await KeyWindowGate.run {
            let log = RowAgentTestLog()
            let window = try await open(RowAgentTestProbe(log: log, topInset: 120, bottomInset: 800),
                                        width: 900, height: 420)
            defer { window.close() }
            log.open(RowAgentTestProbe.tasks[0].id)
            try await settle(300)
            let host = try #require(window.contentView)
            var shown = await AccessibilityTree.nodes(in: host)
            let before = try #require(shown.element("briefing-row-agent-bar"))
            let beforeRow = try #require(log.frames[RowAgentTestProbe.tasks[0].id])
            log.scrollToTop()
            try await settle(300)
            shown = await AccessibilityTree.nodes(in: host)
            let after = try #require(shown.element("briefing-row-agent-bar"))
            let afterRow = try #require(log.frames[RowAgentTestProbe.tasks[0].id])
            let rowDelta = afterRow.minY - beforeRow.minY
            #expect(abs(rowDelta) > 50, "the test did not scroll")
            #expect(abs(after.frame.minY - before.frame.minY + rowDelta) < 1)
            #expect(after.frame.minX == before.frame.minX)
            #expect(afterRow.height == beforeRow.height)
        }
    }

    /// A synthetic click does not fire a SwiftUI tap gesture inside the list's scroll view in this harness (it
    /// lands on the clip view; Buttons still get it), so the open-on-tap is driven through the row's chevron,
    /// and the clicks that must not open are on a quick action and inside the prompt box.
    @Test("a row opens its page from its chevron; a click on its quick action or in its prompt box does not")
    func aClickOnTheRowOpensItsPage() async throws {
        try await KeyWindowGate.run {
            let (vault, _, box) = try await pageVault()
            defer { vault.tearDown() }
            let window = try await open(pageBriefing(vault, box, route: nil), width: 1100, height: 700)
            defer { window.close() }
            @MainActor func nodes() async throws -> [AccessibilityTree.Node] {
                await AccessibilityTree.nodes(in: try #require(window.contentView))
            }
            // The first row is the cursor row, so its quick actions are live buttons.
            WindowEvents.press(WindowEvents.down, in: window)
            try await settle(300)
            var shown = try await nodes()
            var dump = shown.map(\.description).joined(separator: "\n")
            #expect(shown.filter { $0.label == "Start an agent session" }.count == 2,
                    "one agent quick action a row, the live row's not twice:\n\(dump)")
            try #require(try await clickButton("Start an agent session", in: window), "no agent quick action")
            shown = try await nodes()
            dump = shown.map(\.description).joined(separator: "\n")
            #expect(!shown.shows("Previous action item"), "the quick action opened the page:\n\(dump)")
            let field = try #require(shown.element("briefing-row-agent-prompt"), "the prompt box didn't open:\n\(dump)")
            // A click in the prompt box, left of its field: the box's own padding.
            WindowEvents.click(window.convertPoint(fromScreen: NSPoint(x: field.frame.minX - 6, y: field.frame.midY)),
                               in: window)
            try await settle(400)
            shown = try await nodes()
            dump = shown.map(\.description).joined(separator: "\n")
            #expect(!shown.shows("Previous action item"), "a click in the prompt box opened the page:\n\(dump)")
            #expect(shown.element("briefing-row-agent-prompt") != nil, "the prompt box closed:\n\(dump)")
            // The floating bar covers part of the next row. Dismiss it before using that row's chevron.
            WindowEvents.press(Self.escape, in: window)
            try await settle(300)
            shown = try await nodes()
            dump = shown.map(\.description).joined(separator: "\n")
            #expect(shown.element("briefing-row-agent-prompt") == nil, "Escape did not close the row bar")
            // The second row's chevron opens that row's page.
            // Each chevron names its action item for VoiceOver.
            let chevrons = shown.filter { $0.role == "AXButton" && $0.label.hasPrefix("Open action item: ") }
            #expect(chevrons.count == 2, "two rows, two chevrons:\n\(dump)")
            let second = try #require(chevrons.first { $0.label == "Open action item: Book the room" },
                                      "no chevron for Book the room:\n\(dump)")
            WindowEvents.click(window.convertPoint(fromScreen: NSPoint(x: second.frame.midX, y: second.frame.midY)),
                               in: window)
            for _ in 0..<10 where !shown.shows("Previous action item") {
                try await settle(100)
                shown = try await nodes()
            }
            dump = shown.map(\.description).joined(separator: "\n")
            #expect(shown.shows("Previous action item"), "the chevron opened no page:\n\(dump)")
            #expect(!shown.shows("Reply to Priya"), "the page isn't Book the room's:\n\(dump)")
        }
    }

    @Test("a note reference on the page opens on the stack, not in the Knowledge Base")
    func aNoteReferenceOpensOnTheStack() async throws {
        try await KeyWindowGate.run {
            let (vault, _, box) = try await pageVault(
                "# Day\n\n## 🔴 Urgent\n- [ ] [#XI7391] Reply to Priya\n  - Refs: [[people/priya]] · PROJ-1234\n")
            defer { vault.tearDown() }
            let window = try await open(pageBriefing(vault, box, route: .item(Self.replyToPriya)),
                                        width: 1100, height: 700)
            defer { window.close() }
            try #require(try await clickButton("priya", in: window), "no priya reference on the page")
            let nodes = await AccessibilityTree.nodes(in: try #require(window.contentView))
            let dump = nodes.map(\.description).joined(separator: "\n")
            #expect(vault.state.requestedSidebar == nil, "the note went to the Knowledge Base")
            let crumbs = nodes.filter { $0.role == "AXStaticText" || $0.role == "AXButton" }
            let breadcrumbEnd = crumbs.firstIndex { $0.value == "priya" || $0.label == "priya" }
            #expect(breadcrumbEnd != nil, "the crumbs don't end in priya:\n\(dump)")
            #expect(nodes.contains { $0.role == "AXButton" && $0.label == "Reply to Priya" },
                    "the action item is not a crumb under the note:\n\(dump)")
        }
    }

    /// A page that replaces another (a note opened from the item page) takes the keys a turn later; an Esc in
    /// that turn reaches the page slot's holder, which goes Back.
    @Test("Esc pressed right after a note opens from an action item page goes back to that page, then the list")
    func escRightAfterANoteOpensGoesBack() async throws {
        try await KeyWindowGate.run {
            let (vault, _, box) = try await pageVault(
                "# Day\n\n## 🔴 Urgent\n- [ ] [#XI7391] Reply to Priya\n  - Refs: [[people/priya]] · PROJ-1234\n")
            defer { vault.tearDown() }
            let window = try await open(pageBriefing(vault, box, route: .item(Self.replyToPriya)),
                                        width: 1100, height: 700)
            defer { window.close() }
            @MainActor func nodes() async throws -> [AccessibilityTree.Node] {
                await AccessibilityTree.nodes(in: try #require(window.contentView))
            }
            var shown = try await nodes()
            let priya = try #require(shown.first { $0.role == "AXButton" && $0.label.hasPrefix("priya") && $0.frame != .zero },
                                     "no priya reference on the page")
            let itemPageKeys = window.firstResponder
            WindowEvents.click(window.convertPoint(fromScreen: NSPoint(x: priya.frame.midX, y: priya.frame.midY)),
                               in: window)
            // The Esc goes in as soon as the item page has let go of the keys: to the page slot's holder, or to
            // the note page if its own grab already ran. Back either way.
            for _ in 0..<200 where window.firstResponder === itemPageKeys { try await settle(1) }
            #expect(window.firstResponder !== itemPageKeys, "the item page kept the keys after the note opened")
            WindowEvents.press(Self.escape, in: window)
            try await settle(600)
            shown = try await nodes()
            var dump = shown.map(\.description).joined(separator: "\n")
            #expect(shown.contains { $0.label == "Previous action item" }, "not back on the action item page:\n\(dump)")
            #expect(!shown.contains { $0.role == "AXButton" && $0.label == "Reply to Priya" },
                    "the note page is still up:\n\(dump)")
            WindowEvents.press(Self.escape, in: window)
            try await settle(600)
            shown = try await nodes()
            dump = shown.map(\.description).joined(separator: "\n")
            #expect(!shown.contains { $0.role == "AXButton" && $0.label == "Back" }, "a page is still up:\n\(dump)")
            #expect(window.firstResponder is DSFocusSinkView, "the keys are on \(responder(window))")
        }
    }

    @Test("a digest row on the rail opens its note on the stack, not in the Knowledge Base")
    func aRailDigestRowOpensTheNotePage() async throws {
        try await KeyWindowGate.run {
            let (vault, _, box) = try await pageVault("""
                # Day

                ## 🔴 Urgent
                - [ ] [#XI7391] Reply to Priya

                ## 📋 Scout Digest — Dec 9 (14:05)

                ### Files to Review
                - **[[projects/platform-auth]]** — Alex moved the PROJ-1234 launch

                """)
            defer { vault.tearDown() }
            let window = try await open(pageBriefing(vault, box, route: nil), width: 1100, height: 700)
            defer { window.close() }
            try #require(try await clickNode(in: window) { $0.role == "AXButton" && $0.label == "platform-auth" },
                         "no digest row on the rail")
            var nodes: [AccessibilityTree.Node] = []
            for _ in 0..<10 {
                nodes = await AccessibilityTree.nodes(in: try #require(window.contentView))
                if nodes.contains(where: { $0.role == "AXButton" && $0.label == "Back" }),
                   nodes.shows("Suggested Talking Points") { break }
                try await settle(100)
            }
            let dump = nodes.map(\.description).joined(separator: "\n")
            #expect(vault.state.requestedSidebar == nil, "the note went to the Knowledge Base")
            let back = try #require(nodes.first { $0.role == "AXButton" && $0.label == "Back" }, "no page:\n\(dump)")
            let onRow = nodes.filter { abs($0.frame.midY - back.frame.midY) < 6 }
            #expect(onRow.contains { $0.role == "AXButton" && $0.label == "Daily Briefing" }, "no root crumb:\n\(dump)")
            #expect(onRow.contains { $0.label == "platform-auth" || $0.value == "platform-auth" },
                    "the crumbs don't end in platform-auth:\n\(dump)")
        }
    }

    @Test("a meeting row on the rail opens the meeting page on the stack, not in the Knowledge Base")
    func aMeetingRowOpensTheMeetingPage() async throws {
        try await KeyWindowGate.run {
            // One clock for the file, the view and the link, so midnight cannot fall between them.
            let now = ActionItemsDay.today()
            let today = ActionItemsDay.stem(for: now)
            let (vault, _, box) = try await pageVault("""
                # Day

                ## 🔴 Urgent
                - [ ] [#XI7391] Reply to Priya

                ## 📅 Meetings

                | Time | Meeting | Prep | Status |
                |------|---------|------|--------|
                | 09:30 | Platform standup | [[platform-standup/\(today)|prep]] | upcoming |

                """, today: now)
            defer { vault.tearDown() }
            // The prep link's file, where the meeting-prep phase writes it: the page opens on its path.
            let path = "knowledge-base/work/meetings/platform-standup/\(today).md"
            let file = vault.root.appendingPathComponent(path)
            try FileManager.default.createDirectory(at: file.deletingLastPathComponent(),
                                                    withIntermediateDirectories: true)
            try "# Platform standup\n\n## Prep\n\n### Suggested Talking Points\n- Ask Alex about PROJ-1234.\n"
                .write(to: file, atomically: true, encoding: .utf8)
            await vault.state.knowledgeBaseService.reparseAndWait()
            let window = try await open(pageBriefing(vault, box, route: nil, startingOn: now, now: { now }),
                                        width: 1100, height: 700)
            defer { window.close() }
            try #require(try await clickButton("Platform standup, 09:30, open the meeting", in: window),
                         "no meeting row on the rail")
            var nodes: [AccessibilityTree.Node] = []
            for _ in 0..<10 {
                nodes = await AccessibilityTree.nodes(in: try #require(window.contentView))
                if nodes.contains(where: { $0.role == "AXButton" && $0.label == "Back" }),
                   nodes.shows("Suggested Talking Points") { break }
                try await settle(100)
            }
            let dump = nodes.map(\.description).joined(separator: "\n")
            #expect(vault.state.requestedSidebar == nil, "the meeting went to the Knowledge Base")
            let back = try #require(nodes.first { $0.role == "AXButton" && $0.label == "Back" }, "no page:\n\(dump)")
            let onRow = nodes.filter { abs($0.frame.midY - back.frame.midY) < 6 }
                .map { $0.label.isEmpty ? $0.value : $0.label }
            let daily = try #require(onRow.firstIndex(of: "Daily Briefing"), "no root crumb:\n\(dump)")
            let meetings = try #require(onRow[daily...].firstIndex(of: "Meetings today"), "\(dump)")
            #expect(onRow[meetings...].contains("Platform standup"), "\(dump)")
            // The rail's link was resolved to the file's path on the way in, and the page opens on that path.
            #expect(nodes.contains { $0.identifier == MeetingPage.headingIdentifier(path) },
                    "the page is not on the meeting file's resolved path:\n\(dump)")
            // Only the file, found and read, has this part.
            #expect(nodes.contains { $0.role == "AXHeading" && $0.label == "Suggested Talking Points" },
                    "the page did not read the meeting file:\n\(dump)")
            for text in ["Prep", "Notes", "Synthesis"] {
                #expect(nodes.shows(text), "\(text) missing from the meeting page:\n\(dump)")
            }
        }
    }

    @Test("a meeting row on an earlier day's page opens that day's meeting file, whose Notes take text")
    func anEarlierDaysMeetingOpensThatDaysFile() async throws {
        try await KeyWindowGate.run {
            let now = ActionItemsDay.today()
            let yesterday = try #require(Calendar.current.date(byAdding: .day, value: -1, to: now))
            let day = ActionItemsDay.stem(for: yesterday)
            let (vault, _, box) = try await pageVault("""
                # Day

                ## 🔴 Urgent
                - [ ] [#XI7391] Reply to Priya

                ## 📅 Meetings

                | Time | Meeting | Prep | Status |
                |------|---------|------|--------|
                | 09:30 | Platform standup | [[platform-standup/\(day)|prep]] | done |

                """, today: yesterday)
            defer { vault.tearDown() }
            let file = vault.root.appendingPathComponent("knowledge-base/work/meetings/platform-standup/\(day).md")
            try FileManager.default.createDirectory(at: file.deletingLastPathComponent(),
                                                    withIntermediateDirectories: true)
            try "# Platform standup\n\n## Prep\n\n### Suggested Talking Points\n- Ask Alex about PROJ-1234.\n"
                .write(to: file, atomically: true, encoding: .utf8)
            await vault.state.knowledgeBaseService.reparseAndWait()
            let window = try await open(pageBriefing(vault, box, route: nil, startingOn: yesterday, now: { now }),
                                        width: 1100, height: 700)
            defer { window.close() }
            try #require(try await clickButton("Platform standup, 09:30, open the meeting", in: window),
                         "no meeting row on the earlier day's rail")
            var nodes: [AccessibilityTree.Node] = []
            for _ in 0..<15 {
                nodes = await AccessibilityTree.nodes(in: try #require(window.contentView))
                if nodes.contains(where: { $0.identifier == MeetingPage.notesEditorID }) { break }
                try await settle(100)
            }
            let dump = nodes.map(\.description).joined(separator: "\n")
            let back = try #require(nodes.first { $0.role == "AXButton" && $0.label == "Back" }, "no page:\n\(dump)")
            let onRow = nodes.filter { abs($0.frame.midY - back.frame.midY) < 6 }
                .map { $0.label.isEmpty ? $0.value : $0.label }
            let daily = try #require(onRow.firstIndex(of: "Daily Briefing"), "no root crumb:\n\(dump)")
            let name = try #require(onRow[daily...].firstIndex(of: "Platform standup"), "\(dump)")
            #expect(onRow.count > name + 1, "the crumbs do not end in the day:\n\(dump)")
            #expect(!onRow.contains("Meetings today"), "\(dump)")
            // The meeting file is editable though the day is read only: the Notes area takes text.
            func find(_ view: NSView) -> NSTextView? {
                if let text = view as? NSTextView, text.accessibilityIdentifier() == MeetingPage.notesEditorID {
                    return text
                }
                return view.subviews.lazy.compactMap(find).first
            }
            let host = try #require(window.contentView)
            let notes = try #require(find(host), "no Notes area:\n\(dump)")
            let took = window.makeFirstResponder(notes)
            try #require(took, "the Notes area did not take the keys")
            try await settle(300)
            WindowEvents.type("Sam owns the follow-up", in: window)
            let typed = try await eventually { notes.string.contains("Sam owns the follow-up") }
            #expect(typed, "the Notes did not take the text: \(notes.string)")
        }
    }

    @Test("a link to another action item's context note opens that action item's page; Back returns")
    func aContextNoteLinkOpensTheOtherActionItem() async throws {
        try await KeyWindowGate.run {
            let (vault, _, box) = try await pageVault()
            defer { vault.tearDown() }
            let context = vault.root.appendingPathComponent("action-items/context")
            try FileManager.default.createDirectory(at: context, withIntermediateDirectories: true)
            try "---\nupdated: 2026-12-08\n---\nPriya waits on the room: [[action-items/context/IOTA]].\n"
                .write(to: context.appendingPathComponent("XI7391.md"), atomically: true, encoding: .utf8)
            let window = try await open(pageBriefing(vault, box, route: .item(Self.replyToPriya)),
                                        width: 1100, height: 700)
            defer { window.close() }
            @MainActor func nodes() async throws -> [AccessibilityTree.Node] {
                await AccessibilityTree.nodes(in: try #require(window.contentView))
            }
            var shown: [AccessibilityTree.Node] = []
            for _ in 0..<10 {
                shown = try await nodes()
                if shown.contains(where: { $0.role == "AXButton" && $0.label.hasPrefix("IOTA") }) { break }
                try await settle(100)
            }
            try #require(try await clickButton("IOTA", in: window), "no IOTA under Linked notes")
            shown = try await nodes()
            var dump = shown.map(\.description).joined(separator: "\n")
            #expect(vault.state.requestedSidebar == nil, "the link went to the Knowledge Base")
            #expect(shown.contains { $0.role == "AXHeading" && $0.label == "Book the room" },
                    "Book the room's page didn't open:\n\(dump)")
            let back = try #require(shown.first { $0.role == "AXButton" && $0.label == "Back" }, "no page:\n\(dump)")
            let onRow = shown.filter { abs($0.frame.midY - back.frame.midY) < 6 }
                .map { $0.label.isEmpty ? $0.value : $0.label }
            let reply = try #require(onRow.firstIndex(of: "Reply to Priya"), "Reply to Priya is not a crumb:\n\(dump)")
            #expect(onRow[reply...].contains("Book the room"), "the crumbs don't end in Book the room:\n\(dump)")

            try #require(try await clickButton("Back", in: window), "no Back")
            shown = try await nodes()
            dump = shown.map(\.description).joined(separator: "\n")
            #expect(shown.contains { $0.role == "AXHeading" && $0.label == "Reply to Priya" },
                    "Back did not return to Reply to Priya's page:\n\(dump)")
        }
    }

    private static let digestDay = """
        # Day

        ## 🔴 Urgent
        - [ ] [#XI7391] Reply to Priya

        ## 📋 Scout Digest — Dec 9 (14:05)

        ### Files to Review
        - **[[projects/platform-auth]]** — Alex moved the PROJ-1234 launch

        """

    @Test("the digest's ways out to Health and Changes, on its page and on the rail card, open those pages")
    func theDigestLinksOpenTheirPages() async throws {
        try await KeyWindowGate.run {
            for (route, link, page) in [(BriefingRoute.digest, "Health", SidebarItem.health),
                                        (.digest, "Changes", .changes),
                                        (nil, "All runs in Health", .health)] as [(BriefingRoute?, String, SidebarItem)] {
                let (vault, _, box) = try await pageVault(Self.digestDay)
                defer { vault.tearDown() }
                let window = try await open(pageBriefingOpeningPages(vault, box, route: route), width: 1100, height: 700)
                defer { window.close() }
                #expect(vault.state.requestedSidebar == nil)
                try #require(try await clickButton(link, in: window), "no \(link) link")
                #expect(vault.state.requestedSidebar == page, "\(link) asked for \(String(describing: vault.state.requestedSidebar))")
            }
        }
    }

    /// Polls the window's tree until `done` holds, up to about a second.
    private func waitForNodes(in window: NSWindow, until done: ([AccessibilityTree.Node]) -> Bool) async throws
        -> [AccessibilityTree.Node] {
        var nodes: [AccessibilityTree.Node] = []
        for _ in 0..<10 {
            nodes = await AccessibilityTree.nodes(in: try #require(window.contentView))
            if done(nodes) { break }
            try await settle(100)
        }
        return nodes
    }

    @Test("a wikilink in a row opens its note on the stack, not in the Knowledge Base",
          .disabled("a synthetic click does not open a SwiftUI Text link in this harness; the list page's routing is proven by aBoardCardsReferenceOpensOnTheStack (same environment) and checked by hand"))
    func aRowsWikilinkOpensOnTheStack() async throws {
        try await KeyWindowGate.run {
            let (vault, _, box) = try await pageVault(
                "# Day\n\n## 🔴 Urgent\n- [ ] [#XI7391] Reply to Priya\n  Waiting on [[people/sam]] for the numbers.\n")
            defer { vault.tearDown() }
            let window = try await open(pageBriefing(vault, box, route: nil), width: 1100, height: 700)
            defer { window.close() }
            try #require(try await clickNode(in: window) { $0.role == "AXLink" && $0.label == "people/sam" },
                         "no sam link in the row")
            let nodes = try await waitForNodes(in: window) { $0.contains { $0.role == "AXButton" && $0.label == "Back" } }
            let dump = nodes.map(\.description).joined(separator: "\n")
            #expect(vault.state.requestedSidebar == nil, "the note went to the Knowledge Base")
            #expect(nodes.contains { $0.role == "AXButton" && $0.label == "Back" }, "no page opened:\n\(dump)")
        }
    }

    @Test("a Board card's note reference opens on the stack, not in the Knowledge Base")
    func aBoardCardsReferenceOpensOnTheStack() async throws {
        try await KeyWindowGate.run {
            let (vault, _, box) = try await pageVault(
                "# Day\n\n## 🔴 Urgent\n- [ ] [#XI7391] Reply to Priya\n  - Refs: [[people/priya]] · PROJ-1234\n")
            defer { vault.tearDown() }
            vault.state.displayProfileService.currentView = .board
            defer { vault.state.displayProfileService.currentView = .list }
            let window = try await open(pageBriefing(vault, box, route: nil), width: 1100, height: 700)
            defer { window.close() }
            try #require(try await clickButton("Open priya", in: window), "no priya reference on the card")
            let nodes = try await waitForNodes(in: window) { $0.contains { $0.role == "AXButton" && $0.label == "Back" } }
            let dump = nodes.map(\.description).joined(separator: "\n")
            #expect(vault.state.requestedSidebar == nil, "the note went to the Knowledge Base")
            let back = try #require(nodes.first { $0.role == "AXButton" && $0.label == "Back" }, "no page:\n\(dump)")
            let onRow = nodes.filter { abs($0.frame.midY - back.frame.midY) < 6 }
            #expect(onRow.contains { $0.label == "priya" || $0.value == "priya" }, "the crumbs don't end in priya:\n\(dump)")
        }
    }

    @Test("Back from a page opened over the Board leaves the List's folds and cursor alone")
    func backOverTheBoardDoesNoListWork() async throws {
        try await KeyWindowGate.run {
            let (vault, _, box) = try await pageVault(
                "# Day\n\n## 🔴 Urgent\n- [ ] [#XI7391] Reply to Priya\n\n## 🟢 Watching\n- [ ] [#IOTA] Call Sam back\n")
            defer { vault.tearDown() }
            vault.state.displayProfileService.currentView = .board
            defer { vault.state.displayProfileService.currentView = .list }
            let key = ActionItemKey(tag: "IOTA", subject: "Call Sam back")
            let window = try await open(pageBriefing(vault, box, route: .item(key)), width: 1100, height: 700)
            defer { window.close() }
            try #require(try await clickButton("Back", in: window), "no Back")
            vault.state.displayProfileService.currentView = .list
            try await settle(600)
            let nodes = await AccessibilityTree.nodes(in: try #require(window.contentView))
            let dump = nodes.map(\.description).joined(separator: "\n")
            #expect(nodes.shows("Reply to Priya"), "the List did not come back:\n\(dump)")
            #expect(!nodes.contains { $0.label.contains("Call Sam back") || $0.value.contains("Call Sam back") },
                    "Back unfolded Watching for a page opened over the Board:\n\(dump)")
            // The row's title carries the cursor; its buttons name the action item too, for VoiceOver.
            #expect(!nodes.contains { $0.isSelected && $0.role != "AXButton" && $0.label.contains("Reply to Priya") },
                    "\(dump)")
        }
    }

    /// Done on the page of `tag`, the engine rewriting the day as `after` (as scoutctl does before it
    /// returns), then the page closing by itself (the prototype's `act()`): the cursor row afterwards, by the
    /// text of the row the title marks, or nil when no row is.
    private func cursorAfterDoneAndBack(_ before: String, _ after: String, tag: String, subject: String,
                                        snooze: Bool = false)
        async throws -> (row: String?, dump: String) {
        let (vault, recorder, box) = try await pageVault(before)
        defer { vault.tearDown() }
        let file = vault.state.actionItemsDirectory
            .appendingPathComponent("action-items-\(ActionItemsDay.stem(for: ActionItemsDay.today())).md")
        let verb = snooze ? "snooze" : "mark-done"
        recorder.onCall = { call in
            if call.arguments.contains(verb) { try? after.write(to: file, atomically: true, encoding: .utf8) }
        }
        let window = try await open(pageBriefing(vault, box, route: .item(ActionItemKey(tag: tag, subject: subject))),
                                    width: 1100, height: 700)
        defer { window.close() }
        try await settle(300)
        if snooze {
            try #require(try await snoozeTomorrow(from: window), "no Snooze popover")
            for _ in 0..<20 where await recorder.calls.filter({ $0.arguments.contains("snooze") }).isEmpty {
                try await settle(100)
            }
        } else {
            WindowEvents.press(Self.d, in: window)
            _ = try await waitForMarkDone(recorder)
        }
        try await settle(800)
        let nodes = await AccessibilityTree.nodes(in: try #require(window.contentView))
        let dump = nodes.map(\.description).joined(separator: "\n")
        let rows = ["Reply to Priya", "Book the room", "Call Sam back"]
        // The row's title carries the cursor; its buttons name the action item too, for VoiceOver.
        let selected = rows.first { text in
            nodes.contains { $0.isSelected && $0.role != "AXButton" && ($0.label.contains(text) || $0.value.contains(text)) }
        }
        return (selected, dump)
    }

    @Test("Done on an action item's page goes back to the list, the cursor on the row now in its place")
    func backAfterDoneLandsOnTheNeighbour() async throws {
        try await KeyWindowGate.run {
            let three = "# Day\n\n## 🔴 Urgent\n- [ ] [#XI7391] Reply to Priya\n- [ ] [#IOTA] Book the room\n- [ ] [#NTX] Call Sam back\n\n## ✅ Done\n"
            // The middle row: the one below takes its place.
            var result = try await cursorAfterDoneAndBack(three,
                "# Day\n\n## 🔴 Urgent\n- [ ] [#XI7391] Reply to Priya\n- [ ] [#NTX] Call Sam back\n\n## ✅ Done\n- [x] [#IOTA] Book the room\n",
                tag: "IOTA", subject: "Book the room")
            #expect(result.row == "Call Sam back", "\(result.dump)")
            // The last row: the one above.
            result = try await cursorAfterDoneAndBack(three,
                "# Day\n\n## 🔴 Urgent\n- [ ] [#XI7391] Reply to Priya\n- [ ] [#IOTA] Book the room\n\n## ✅ Done\n- [x] [#NTX] Call Sam back\n",
                tag: "NTX", subject: "Call Sam back")
            #expect(result.row == "Book the room", "\(result.dump)")
            // The only row: no row is left to hold the cursor.
            result = try await cursorAfterDoneAndBack("# Day\n\n## 🔴 Urgent\n- [ ] [#XI7391] Reply to Priya\n\n## ✅ Done\n",
                "# Day\n\n## 🔴 Urgent\n\n## ✅ Done\n- [x] [#XI7391] Reply to Priya\n",
                tag: "XI7391", subject: "Reply to Priya")
            #expect(result.row == nil, "\(result.dump)")
            #expect(!result.dump.contains("Previous action item"), "the page is still up:\n\(result.dump)")
        }
    }

    private static let s = ("s", UInt16(1))

    /// Polls for the engine's mark-done calls, up to 2 s.
    private func waitForMarkDone(_ recorder: RecordingRunner) async throws -> Int {
        var calls = 0
        for _ in 0..<100 {  // up to 10 s: CI's runner
            calls = await markDoneCalls(recorder)
            if calls > 0 { break }
            try await settle(100)
        }
        return calls
    }

    @Test("a click into the context note's text leaves the page its keys: D then marks done")
    func aClickIntoTextKeepsThePageKeys() async throws {
        try await KeyWindowGate.run {
            let (vault, recorder, box) = try await pageVault()
            defer { vault.tearDown() }
            let context = vault.root.appendingPathComponent("action-items/context")
            try FileManager.default.createDirectory(at: context, withIntermediateDirectories: true)
            try "Waiting on Sam for the numbers.\n"
                .write(to: context.appendingPathComponent("XI7391.md"), atomically: true, encoding: .utf8)
            let window = try await open(pageBriefing(vault, box, route: .item(Self.replyToPriya)),
                                        width: 1100, height: 700)
            defer { window.close() }
            try #require(try await clickNode(in: window, x: 12) {
                $0.label.contains("Waiting on Sam") || $0.value.contains("Waiting on Sam")
            }, "no note text on the page")
            let afterClick = responder(window)
            WindowEvents.press(Self.d, in: window)
            let calls = try await waitForMarkDone(recorder)
            #expect(calls == 1, "D after a click into the note did nothing; the click left the keys on \(afterClick)")
        }
    }

    @Test("S on an action item page opens the Snooze popover")
    func sOpensTheSnoozePopover() async throws {
        try await KeyWindowGate.run {
            let (vault, _, box) = try await pageVault()
            defer { vault.tearDown() }
            let window = try await open(pageBriefing(vault, box, route: .item(Self.replyToPriya)),
                                        width: 1100, height: 700)
            defer { window.close() }
            @MainActor func popover() -> NSWindow? {
                NSApp.windows.first { $0 !== window && $0.isVisible && String(describing: type(of: $0)).contains("Popover") }
            }
            try #require(popover() == nil, "a popover is open before S")
            WindowEvents.press(Self.s, in: window)
            try await settle(500)
            let open = popover()
            #expect(open != nil, "S opened no popover; the keys are on \(responder(window))")
            open?.close()
        }
    }

    private func focusAskBar(in window: NSWindow) async throws {
        let event = try #require(NSEvent.keyEvent(with: .keyDown, location: .zero, modifierFlags: .command,
                                                  timestamp: ProcessInfo.processInfo.systemUptime,
                                                  windowNumber: window.windowNumber, context: nil,
                                                  characters: "k", charactersIgnoringModifiers: "k",
                                                  isARepeat: false, keyCode: 40))
        let before = window.firstResponder
        _ = window.performKeyEquivalent(with: event)
        // Ask's own field, not the text box that held the keys before ⌘K (a comment box is an NSText too).
        func inAsk() -> Bool { window.firstResponder is NSText && window.firstResponder !== before }
        for _ in 0..<50 where !inAsk() { try await settle(100) }  // up to 5 s on CI
        try #require(inAsk(), "Ask did not take the keys")
    }

    @Test("D types in Ask until Esc gives the action item page its keys back")
    func escapeFromAskReturnsThePageKeys() async throws {
        try await KeyWindowGate.run {
            let (vault, recorder, box) = try await pageVault()
            defer { vault.tearDown() }
            let view = pageBriefing(vault, box, route: .item(Self.replyToPriya))
                .modifier(AskBar(scoutDirectory: vault.root))
            let window = try await BriefingNoteWindow.open(view)
            defer { window.close() }
            let page = try #require(window.firstResponder as? DSFocusSinkView)
            try await focusAskBar(in: window)
            WindowEvents.type("d", in: window)
            try await settle(400)
            let shown = await AccessibilityTree.nodes(in: try #require(window.contentView))
            #expect(shown.first { $0.label == "Ask Claude" }?.value == "d")
            #expect(await markDoneCalls(recorder) == 0)
            WindowEvents.press(Self.escape, in: window)
            try await settle()
            #expect(window.firstResponder === page)
            WindowEvents.press(Self.d, in: window)
            #expect(try await waitForMarkDone(recorder) == 1)
        }
    }

    @Test("a Done the clock refuses after midnight says so at the bar")
    func aRefusedDoneSaysSoAtTheBar() async throws {
        try await KeyWindowGate.run {
            let (vault, recorder, box) = try await pageVault()
            defer { vault.tearDown() }
            final class Clock { var now = ActionItemsDay.today() }
            let clock = Clock()
            let window = try await open(pageBriefing(vault, box, route: .item(Self.replyToPriya),
                                                     now: { clock.now }),
                                        width: 1100, height: 700)
            defer { window.close() }
            clock.now = Calendar.current.date(byAdding: .day, value: 1, to: clock.now)!
            WindowEvents.press(Self.d, in: window)
            try await settle(600)
            #expect(await markDoneCalls(recorder) == 0, "the refused Done reached the engine")
            let nodes = await AccessibilityTree.nodes(in: try #require(window.contentView))
            let dump = nodes.map { "\($0.description) \($0.frame)" }.joined(separator: "\n")
            let message = nodes.first { $0.label.contains("This day is read only") || $0.value.contains("This day is read only") }
            let found = try #require(message, "no refusal on the page:\n\(dump)")
            // The bar is the page's last 100-odd points; the comments are far above it.
            #expect(found.frame.minY - window.frame.minY < 140, "the refusal is not at the bar:\n\(dump)")
        }
    }

    /// Today's page, a draft (or none) in the comment box, then midnight (the clock moves and `DayTick`
    /// fires, as `NSCalendarDayChanged` makes it). Returns the text of the box holding the draft afterwards
    /// (nil when it is gone), whether a click on that box still reaches it, and the box's AX node.
    private func dayTurnsReadOnly(draft: String?) async throws
        -> (text: String?, clickReaches: Bool, node: AccessibilityTree.Node?, dump: String) {
        let (vault, _, box) = try await pageVault()
        defer { vault.tearDown() }
        final class Clock { var now = ActionItemsDay.today() }
        let clock = Clock()
        let window = try await open(pageBriefing(vault, box, route: .item(Self.replyToPriya), now: { clock.now }),
                                    width: 1100, height: 700)
        defer { window.close() }
        let before = await AccessibilityTree.nodes(in: try #require(window.contentView))
        try #require(before.contains { $0.role == "AXTextArea" },
                     "no comment box before midnight:\n\(before.map(\.description).joined(separator: "\n"))")
        if let draft {
            try #require(try await focusCommentBox(in: window) != nil, "no comment box on the page")
            WindowEvents.type(draft, in: window)
            try await settle()
            WindowEvents.press(Self.escape, in: window)
            try await settle()
        }
        clock.now = Calendar.current.date(byAdding: .day, value: 1, to: clock.now)!
        DayTick.shared.objectWillChange.send()
        try await settle(600)
        let nodes = await AccessibilityTree.nodes(in: try #require(window.contentView))
        let dump = nodes.map { "\($0.description) \($0.frame)" }.joined(separator: "\n")
        try #require(nodes.shows("Read only: this is "), "the page did not turn read only:\n\(dump)")
        let node = nodes.first { $0.role == "AXTextArea" }
        // A disabled view takes no hit test: look the box's text view up in the window by its draft.
        @MainActor func textViews(in view: NSView) -> [NSTextView] {
            (view as? NSTextView).map { [$0] } ?? view.subviews.flatMap { textViews(in: $0) }
        }
        let host = try #require(window.contentView)
        let draftBox = draft.flatMap { draft in textViews(in: host).first { $0.string == draft } }
        // Disabled: SwiftUI keeps the text view editable and takes it out of hit testing.
        let reaches = draftBox.map { box in
            host.hitTest(host.convert(box.convert(NSPoint(x: box.bounds.midX, y: box.bounds.midY), to: nil),
                                      from: nil)) === box
        } ?? false
        return (draftBox?.string, reaches, node, dump)
    }

    @Test("a day that turns read only keeps a comment draft in its box, disabled")
    func aDraftOutlivesMidnight() async throws {
        try await KeyWindowGate.run {
            let result = try await dayTurnsReadOnly(draft: "x")
            #expect(result.text == "x", "the box with the draft went away:\n\(result.dump)")
            #expect(result.node?.value == "x", "the box is not on the page:\n\(result.dump)")
            #expect(!result.clickReaches, "a click still reaches the box on a read-only day")
        }
    }

    @Test("a day that turns read only with an empty comment box drops the box")
    func anEmptyBoxGoesAtMidnight() async throws {
        try await KeyWindowGate.run {
            let result = try await dayTurnsReadOnly(draft: nil)
            #expect(result.node == nil, "an empty box stayed on a read-only day:\n\(result.dump)")
        }
    }

    @Test("Open on today keeps the page and looks the action item up in today's file")
    func openOnTodayReResolvesThePage() async throws {
        try await KeyWindowGate.run {
            let (vault, _, box) = try await pageVault("# Day\n\n## 🔴 Urgent\n- [ ] [#IOTA] Book the room\n")
            defer { vault.tearDown() }
            let yesterday = Calendar.current.date(byAdding: .day, value: -1, to: ActionItemsDay.today())!
            try "# Day\n\n## 🔴 Urgent\n- [ ] [#XI7391] Reply to Priya\n"
                .write(to: vault.state.actionItemsDirectory
                    .appendingPathComponent("action-items-\(ActionItemsDay.stem(for: yesterday)).md"),
                       atomically: true, encoding: .utf8)
            await vault.state.actionItemsDocumentService.load(date: yesterday)
            let window = try await open(pageBriefing(vault, box, route: .item(Self.replyToPriya),
                                                     startingOn: yesterday),
                                        width: 1100, height: 700)
            defer { window.close() }
            try #require(try await clickButton("Open on today", in: window), "no Open on today")
            var nodes: [AccessibilityTree.Node] = []
            for _ in 0..<10 {
                nodes = await AccessibilityTree.nodes(in: try #require(window.contentView))
                if nodes.shows("#XI7391 is not in today's file.") { break }
                try await settle(200)
            }
            let dump = nodes.map(\.description).joined(separator: "\n")
            #expect(nodes.shows("#XI7391 is not in today's file."), "\(dump)")
            #expect(!nodes.shows("Read only"), "the page still shows the earlier day:\n\(dump)")
        }
    }

    @Test("a cross-ref on the page opens that action item's page; one the day lacks says so")
    func aCrossRefOpensItsPage() async throws {
        try await KeyWindowGate.run {
            let (vault, _, box) = try await pageVault(
                "# Day\n\n## 🔴 Urgent\n- [ ] [#XI7391] Reply to Priya\n  - Refs: #IOTA · #NTX\n- [ ] [#IOTA] Book the room\n")
            defer { vault.tearDown() }
            let window = try await open(pageBriefing(vault, box, route: .item(Self.replyToPriya)),
                                        width: 1100, height: 700)
            defer { window.close() }
            try #require(try await clickButton("#NTX", in: window), "no #NTX row")
            let toast = await AccessibilityTree.nodes(in: try #require(window.contentView))
            #expect(toast.shows("#NTX isn't in this day's file."),
                    "no toast for a cross-ref the day lacks:\n\(toast.map(\.description).joined(separator: "\n"))")
            try #require(try await clickButton("#IOTA", in: window), "no #IOTA row")
            let nodes = await AccessibilityTree.nodes(in: try #require(window.contentView))
            let dump = nodes.map(\.description).joined(separator: "\n")
            #expect(nodes.contains { $0.role == "AXButton" && $0.label == "Reply to Priya" },
                    "Reply to Priya is not a crumb under the new page:\n\(dump)")
            #expect(nodes.contains { $0.role == "AXHeading" && $0.label == "Book the room" },
                    "Book the room's page didn't open:\n\(dump)")
        }
    }

    @Test("Esc on a note page goes back one level, to the action item page")
    func escOnANotePageGoesBackOneLevel() async throws {
        try await notePageEsc(clickingIntoTheNote: false)
    }

    /// A click into the rendered note gives the web view the keys (so a selection there can be copied); Esc
    /// still goes back, from the page inside it.
    @Test("Esc after a click into the rendered note still goes back one level")
    func escAfterAClickIntoTheNoteGoesBack() async throws {
        try await notePageEsc(clickingIntoTheNote: true)
    }

    private func notePageEsc(clickingIntoTheNote: Bool) async throws {
        try await KeyWindowGate.run {
            let (vault, _, box) = try await pageVault(
                "# Day\n\n## 🔴 Urgent\n- [ ] [#XI7391] Reply to Priya\n  - Refs: [[people/priya]] · PROJ-1234\n")
            defer { vault.tearDown() }
            try "Priya owns the tracing job.\n"
                .write(to: vault.root.appendingPathComponent("knowledge-base/people/priya.md"),
                       atomically: true, encoding: .utf8)
            await vault.state.knowledgeBaseService.reparseAndWait()
            let window = try await open(pageBriefing(vault, box, route: .item(Self.replyToPriya)),
                                        width: 1100, height: 700)
            defer { window.close() }
            try #require(try await clickButton("priya", in: window), "no priya reference on the page")
            // The reader's page loads and renders the note.
            try await settle(1500)
            let onNote = await AccessibilityTree.nodes(in: try #require(window.contentView))
            let noteDump = onNote.map { "\($0.description) \($0.frame)" }.joined(separator: "\n")
            try #require(onNote.contains { $0.role == "AXButton" && $0.label.hasPrefix("Open in Knowledge Base") },
                         "the note page never showed:\n\(noteDump)")
            #expect(window.firstResponder is DSFocusSinkView, "the keys are on \(responder(window))")
            if clickingIntoTheNote {
                let note = try #require(onNote.first { $0.label == "Note" && $0.frame != .zero }, "\(noteDump)")
                let point = window.convertPoint(fromScreen: NSPoint(x: note.frame.midX, y: note.frame.maxY - 40))
                let host = try #require(window.contentView)
                let webView = try #require(host.hitTest(host.convert(point, from: nil)) as? WKWebView,
                                           "the click point is not on the reader")
                WindowEvents.click(point, in: window)
                try await settle(300)
                // In this process WebKit does not take the keys from a synthetic click (the window's first
                // responder stays put), where a real click gives them to the web view. Put them there as the
                // real click does; the page's click watcher sees that change.
                if window.firstResponder !== webView { window.makeFirstResponder(webView) }
                try await settle(600)
                #expect(window.firstResponder is WKWebView,
                        "the click left the keys on \(responder(window)), so a selection could not be copied")
            }
            WindowEvents.press(Self.escape, in: window)
            try await settle(800)
            let nodes = await AccessibilityTree.nodes(in: try #require(window.contentView))
            let dump = nodes.map(\.description).joined(separator: "\n")
            #expect(!nodes.contains { $0.role == "AXButton" && $0.label.hasPrefix("Open in Knowledge Base") },
                    "Esc left the note page up:\n\(dump)")
            #expect(nodes.shows("Context note"), "Esc did not land on the action item page:\n\(dump)")
        }
    }
}

// MARK: - Final fix wave: drafts, ⌘↵ under a page, a page whose action item left the day, Done goes Back

extension FocusContainerWindowTests {
    private func commentCalls(_ recorder: RecordingRunner) async -> Int {
        await recorder.calls.filter { $0.arguments.contains("add-comment") }.count
    }

    /// ⌘↵ as AppKit hands a key equivalent round: to the window before the first responder's keyDown.
    /// (`WindowEvents.press` sends a key down to the first responder, and a text view takes ⌘↵ itself.)
    private func pressCommandReturn(in window: NSWindow) {
        guard let event = NSEvent.keyEvent(with: .keyDown, location: .zero, modifierFlags: .command,
                                           timestamp: ProcessInfo.processInfo.systemUptime,
                                           windowNumber: window.windowNumber, context: nil, characters: "\r",
                                           charactersIgnoringModifiers: "\r", isARepeat: false, keyCode: 36)
        else { return }
        _ = window.performKeyEquivalent(with: event)
    }

    /// The comment lives in PageDrafts while the page is away. Ask owns its draft across pages.
    @Test("Back from a note keeps the action item's comment draft and the Ask draft")
    func draftsOutliveANoteOpenedOver() async throws {
        try await KeyWindowGate.run {
            let (vault, _, box) = try await pageVault(
                "# Day\n\n## 🔴 Urgent\n- [ ] [#XI7391] Reply to Priya\n  - Refs: [[people/priya]] · PROJ-1234\n")
            defer { vault.tearDown() }
            let view = pageBriefing(vault, box, route: .item(Self.replyToPriya))
                .modifier(AskBar(scoutDirectory: vault.root))
            let window = try await BriefingNoteWindow.open(view)
            defer { window.close() }
            try #require(try await focusCommentBox(in: window) != nil, "no comment box on the page")
            WindowEvents.type("half", in: window)
            try await settle()
            try await focusAskBar(in: window)
            WindowEvents.type("go", in: window)
            try await settle()
            try #require(try await clickButton("priya", in: window), "no priya reference on the page")
            var shown = await AccessibilityTree.nodes(in: try #require(window.contentView))
            try #require(!shown.contains { $0.role == "AXTextArea" },
                         "the note page did not open:\n\(shown.map(\.description).joined(separator: "\n"))")
            try #require(try await clickButton("Back", in: window), "no Back on the note page")
            try await settle(400)
            shown = await AccessibilityTree.nodes(in: try #require(window.contentView))
            let dump = shown.map(\.description).joined(separator: "\n")
            #expect(shown.first { $0.role == "AXTextArea" }?.value == "half", "the comment draft is gone:\n\(dump)")
            #expect(shown.first { $0.label == "Ask Claude" }?.value == "go", "the Ask draft is gone:\n\(dump)")
        }
    }

    /// The list under a page keeps its cursor row, whose Done binds ⌘↵: while a page is up it must not, or
    /// two buttons hold one key and the comment box's ⌘↵ could mark the row done instead.
    @Test("⌘↵ in the comment box of a page opened from a row posts the comment and leaves the row open")
    func commandReturnOnAPageOpenedFromARowComments() async throws {
        try await KeyWindowGate.run {
            let (vault, recorder, box) = try await pageVault()
            defer { vault.tearDown() }
            let window = try await open(pageBriefing(vault, box, route: nil), width: 1100, height: 700)
            defer { window.close() }
            try #require(window.firstResponder is DSFocusSinkView, "the list didn't take the keys: \(responder(window))")
            for _ in 0..<2 {
                WindowEvents.press(WindowEvents.down, in: window)
                try await settle(200)
            }
            WindowEvents.press(Self.returnKey, in: window)
            try await settle(600)
            let shown = await AccessibilityTree.nodes(in: try #require(window.contentView))
            try #require(shown.contains { $0.label == "Previous action item" },
                         "Return opened no page:\n\(shown.map(\.description).joined(separator: "\n"))")
            try #require(try await focusCommentBox(in: window) != nil, "no comment box on the page")
            WindowEvents.type("ok", in: window)
            try await settle()
            pressCommandReturn(in: window)
            var comments = 0
            for _ in 0..<20 {
                comments = await commentCalls(recorder)
                if comments > 0 { break }
                try await settle(100)
            }
            #expect(comments == 1, "⌘↵ in the comment box made \(comments) comment calls")
            #expect(await markDoneCalls(recorder) == 0, "⌘↵ in the comment box marked the list's cursor row done")
        }
    }

    /// S, then the popover's "Tomorrow", clicked in the popover's own window. False when either is missing.
    private func snoozeTomorrow(from window: NSWindow) async throws -> Bool {
        WindowEvents.press(Self.s, in: window)
        try await settle(500)
        guard let popover = NSApp.windows.first(where: {
            $0 !== window && $0.isVisible && String(describing: type(of: $0)).contains("Popover")
        }), let host = popover.contentView, let page = window.contentView else { return false }
        // An assistive client reads a popover as an `AXPopover` under the window it opened from, so that
        // window is read first; the popover's own window only if it is not there.
        let isTomorrow = { (node: AccessibilityTree.Node) in
            node.label.hasPrefix("Tomorrow") || node.value.hasPrefix("Tomorrow")
        }
        var nodes = await AccessibilityTree.nodes(in: page)
        if !nodes.contains(where: isTomorrow) { nodes = await AccessibilityTree.nodes(in: host) }
        guard let node = nodes.first(where: isTomorrow),
              node.frame != .zero else {
            Issue.record("no Tomorrow in the popover:\n\(nodes.map(\.description).joined(separator: "\n"))")
            return false
        }
        WindowEvents.click(popover.convertPoint(fromScreen: NSPoint(x: node.frame.midX, y: node.frame.midY)),
                           in: popover)
        try await settle(200)
        return true
    }

    @Test func askDraftsFollowTheActionItemWhilePaging() async throws {
        try await KeyWindowGate.run {
            let (vault, _, box) = try await pageVault()
            defer { vault.tearDown() }
            let suite = "scout.tests.\(UUID().uuidString)"
            let defaults = try #require(UserDefaults(suiteName: suite))
            defer { defaults.removePersistentDomain(forName: suite) }
            defaults.set("code", forKey: "briefingAgentLauncher")
            let sent = SentPrompts()
            let view = pageBriefing(vault, box, route: .item(Self.replyToPriya))
                .modifier(AskBar(scoutDirectory: vault.root))
                .defaultAppStorage(defaults)
                .environment(\.askLauncher, { _, prompt in sent.prompts.append(prompt) })
            let window = try await BriefingNoteWindow.open(view)
            defer { window.close() }
            let host = try #require(window.contentView)
            try await focusAskBar(in: window)
            WindowEvents.type("draft for priya", in: window)
            try await settle()
            try #require(try await clickButton("Next action item", in: window))
            let second = await AccessibilityTree.nodes(in: host)
            #expect(second.first { $0.label == "Ask Claude" }?.value == "")
            try #require(await AccessibilityTree.press("ask-send", in: host))
            for _ in 0..<20 where sent.prompts.isEmpty { try await settle(100) }
            let prompt = try #require(sent.prompts.first)
            #expect(prompt.contains("[#IOTA] Book the room"))
            #expect(!prompt.contains("draft for priya"))
            try #require(try await clickButton("Previous action item", in: window))
            let first = await AccessibilityTree.nodes(in: host)
            #expect(first.first { $0.label == "Ask Claude" }?.value == "draft for priya")
        }
    }

    @Test("Ask sends the action item with the question and stays empty after Back from a note")
    func aSentPromptLeavesNoDraft() async throws {
        try await KeyWindowGate.run {
            let (vault, _, box) = try await pageVault(
                "# Day\n\n## 🔴 Urgent\n- [ ] [#XI7391] Reply to Priya\n  - Refs: [[people/priya]] · PROJ-1234\n")
            defer { vault.tearDown() }
            let suite = "scout.tests.\(UUID().uuidString)"
            let defaults = try #require(UserDefaults(suiteName: suite))
            defer { defaults.removePersistentDomain(forName: suite) }
            defaults.set("code", forKey: "briefingAgentLauncher")
            let sent = SentPrompts()
            let view = pageBriefing(vault, box, route: .item(Self.replyToPriya))
                .modifier(AskBar(scoutDirectory: vault.root))
                .defaultAppStorage(defaults)
                .environment(\.askLauncher, { _, prompt in sent.prompts.append(prompt) })
                .environment(\.promptSender, { _, _, _, _ in
                    Issue.record("This action item has no session")
                    return ""
                })
            let window = try await BriefingNoteWindow.open(view)
            defer { window.close() }
            try await focusAskBar(in: window)
            WindowEvents.type("go", in: window)
            WindowEvents.press(Self.returnKey, in: window)
            for _ in 0..<20 where sent.prompts.isEmpty { try await settle(100) }
            try #require(sent.prompts.count == 1, "the prompt was not sent")
            #expect(sent.prompts[0].hasPrefix("go\n\n"))
            #expect(sent.prompts[0].contains("[#XI7391] Reply to Priya"))
            try #require(try await clickButton("priya", in: window), "no priya reference on the page")
            let note = await AccessibilityTree.nodes(in: try #require(window.contentView))
            try #require(!note.contains { $0.role == "AXTextArea" }, "the note did not open")
            try #require(try await clickButton("Back", in: window), "no Back on the note page")
            try await settle(400)
            let shown = await AccessibilityTree.nodes(in: try #require(window.contentView))
            let dump = shown.map(\.description).joined(separator: "\n")
            #expect(shown.contains { $0.role == "AXHeading" && $0.label == "Reply to Priya" }, "\(dump)")
            #expect(shown.first { $0.label == "Ask Claude" }?.value == "", "the sent draft came back:\n\(dump)")
        }
    }

    @Test("a Done clicked on the bar, then D while it is in flight, sends one Done")
    func aClickThenDSendsOneDone() async throws {
        try await KeyWindowGate.run {
            let (vault, recorder, box) = try await pageVault()
            defer { vault.tearDown() }
            recorder.onCall = { call in if call.arguments.contains("mark-done") { Thread.sleep(forTimeInterval: 1) } }
            let window = try await open(pageBriefing(vault, box, route: .item(Self.replyToPriya)),
                                        width: 1100, height: 700)
            defer { window.close() }
            try #require(try await clickButton("Done", in: window), "no Done on the bar")
            WindowEvents.press(Self.d, in: window)
            try await settle(2000)
            let dones = await markDoneCalls(recorder)
            #expect(dones == 1, "a click and D sent \(dones) Dones")
        }
    }

    @Test("a Snooze from the popover, then D while it is in flight, sends no Done")
    func aSnoozeThenDSendsNoDone() async throws {
        try await KeyWindowGate.run {
            let (vault, recorder, box) = try await pageVault()
            defer { vault.tearDown() }
            recorder.onCall = { call in if call.arguments.contains("snooze") { Thread.sleep(forTimeInterval: 1) } }
            let window = try await open(pageBriefing(vault, box, route: .item(Self.replyToPriya)),
                                        width: 1100, height: 700)
            defer { window.close() }
            try await settle(300)
            try #require(try await snoozeTomorrow(from: window), "no Snooze popover")
            WindowEvents.press(Self.d, in: window)
            try await settle(2000)
            let snoozes = await recorder.calls.filter { $0.arguments.contains("snooze") }.count
            let dones = await markDoneCalls(recorder)
            #expect(snoozes == 1, "\(snoozes) snoozes sent")
            #expect(dones == 0, "D during a Snooze sent a Done")
        }
    }

    @Test("a comment draft left by Back is gone when the page opens again")
    func aDraftLeftByBackIsGone() async throws {
        try await KeyWindowGate.run {
            let (vault, _, box) = try await pageVault()
            defer { vault.tearDown() }
            let window = try await open(pageBriefing(vault, box, route: nil), width: 1100, height: 700)
            defer { window.close() }
            try await settle(300)
            // Opened from its row both times: the same route, so the same draft key.
            try #require(try await clickButton("Open action item: Reply to Priya", in: window), "no row to open")
            try #require(try await focusCommentBox(in: window) != nil, "no comment box on the page")
            WindowEvents.type("half", in: window)
            try await settle()
            try #require(try await clickButton("Back", in: window), "no Back")
            try await settle(400)
            try #require(try await clickButton("Open action item: Reply to Priya", in: window), "no row to open again")
            try await settle(400)
            let shown = await AccessibilityTree.nodes(in: try #require(window.contentView))
            let dump = shown.map(\.description).joined(separator: "\n")
            try #require(shown.contains { $0.label == "Previous action item" }, "the page did not open:\n\(dump)")
            #expect(shown.first { $0.role == "AXTextArea" }?.value == "", "the draft came back:\n\(dump)")
        }
    }

    @Test("Snooze on a page puts the cursor on the row now in its place, not on the snoozed row")
    func theCursorLeavesASnoozedRow() async throws {
        try await KeyWindowGate.run {
            let three = "# Day\n\n## 🔴 Urgent\n- [ ] [#XI7391] Reply to Priya\n- [ ] [#IOTA] Book the room\n- [ ] [#NTX] Call Sam back\n"
            let tomorrow = ActionItemsDay.stem(for: Calendar.current.date(byAdding: .day, value: 1,
                                                                          to: ActionItemsDay.today())!)
            // Snoozed: the row stays where it was, with its chip.
            let result = try await cursorAfterDoneAndBack(three,
                "# Day\n\n## 🔴 Urgent\n- [ ] [#XI7391] Reply to Priya\n- [ ] [#IOTA] Book the room\n  - snoozed-until: \(tomorrow) (from-kind: urgent)\n- [ ] [#NTX] Call Sam back\n",
                tag: "IOTA", subject: "Book the room", snooze: true)
            #expect(result.row == "Call Sam back", "\(result.dump)")
        }
    }

    @Test("Done on a page with the Done section open puts the cursor on the row now in its place, not on the done row")
    func theCursorLeavesADoneRowStillDrawn() async throws {
        try await KeyWindowGate.run {
            let (vault, recorder, box) = try await pageVault(
                "# Day\n\n## 🔴 Urgent\n- [ ] [#XI7391] Reply to Priya\n- [ ] [#IOTA] Book the room\n- [ ] [#NTX] Call Sam back\n\n## ✅ Done\n- [x] [#BBBB] Send the agenda\n")
            defer { vault.tearDown() }
            let file = vault.state.actionItemsDirectory
                .appendingPathComponent("action-items-\(ActionItemsDay.stem(for: ActionItemsDay.today())).md")
            let after = "# Day\n\n## 🔴 Urgent\n- [ ] [#XI7391] Reply to Priya\n- [ ] [#NTX] Call Sam back\n\n## ✅ Done\n- [x] [#BBBB] Send the agenda\n- [x] [#IOTA] Book the room\n"
            recorder.onCall = { call in
                if call.arguments.contains("mark-done") { try? after.write(to: file, atomically: true, encoding: .utf8) }
            }
            let window = try await open(pageBriefing(vault, box, route: nil), width: 1100, height: 700)
            defer { window.close() }
            try await settle(300)
            // The status filter shows open action items only, by default; All draws the Done section, folded.
            try #require(try await clickButton("All", in: window), "no status filter")
            try #require(try await clickNode(in: window) {
                // The folded section's header line ("DONE, 1"), not the status filter's "Done".
                $0.role == "AXButton" && $0.label.hasPrefix("DONE,") && $0.value == "Collapsed"
            }, "no folded Done section")
            try #require(try await clickButton("Open action item: Book the room", in: window), "no row to open")
            try await settle(300)
            WindowEvents.press(Self.d, in: window)
            _ = try await waitForMarkDone(recorder)
            try await settle(800)
            let nodes = await AccessibilityTree.nodes(in: try #require(window.contentView))
            let dump = nodes.map(\.description).joined(separator: "\n")
            try #require(!nodes.contains { $0.label == "Previous action item" }, "the page is still up:\n\(dump)")
            try #require(nodes.shows("Send the agenda"), "the Done section is folded:\n\(dump)")
            try #require(nodes.shows("Book the room"), "the done row is not drawn:\n\(dump)")
            let selected = ["Reply to Priya", "Book the room", "Call Sam back"].first { text in
                nodes.contains { $0.isSelected && $0.role != "AXButton" && ($0.label.contains(text) || $0.value.contains(text)) }
            }
            #expect(selected == "Call Sam back", "\(dump)")
        }
    }

    @Test("⌘↵ on a page opened from a row, the page holding the keys, writes nothing")
    func commandReturnOnThePageItselfWritesNothing() async throws {
        try await KeyWindowGate.run {
            let (vault, recorder, box) = try await pageVault()
            defer { vault.tearDown() }
            let window = try await open(pageBriefing(vault, box, route: nil), width: 1100, height: 700)
            defer { window.close() }
            try #require(window.firstResponder is DSFocusSinkView, "the list didn't take the keys: \(responder(window))")
            WindowEvents.press(WindowEvents.down, in: window)
            try await settle(200)
            WindowEvents.press(Self.returnKey, in: window)
            try await settle(600)
            let shown = await AccessibilityTree.nodes(in: try #require(window.contentView))
            try #require(shown.contains { $0.label == "Previous action item" },
                         "Return opened no page:\n\(shown.map(\.description).joined(separator: "\n"))")
            try #require(!(window.firstResponder is NSText), "the comment box has the keys: \(responder(window))")
            pressCommandReturn(in: window)
            try await settle(1000)
            let calls = await recorder.calls.map(\.arguments)
            #expect(calls.isEmpty, "⌘↵ on the page wrote: \(calls)")
        }
    }

    @Test("a Done that failed closes nothing: Back puts the cursor on the action item's own row")
    func backAfterAFailedDoneLandsOnItsOwnRow() async throws {
        try await KeyWindowGate.run {
            let (vault, recorder, box) = try await pageVault(
                "# Day\n\n## 🔴 Urgent\n- [ ] [#XI7391] Reply to Priya\n- [ ] [#IOTA] Book the room\n- [ ] [#NTX] Call Sam back\n")
            defer { vault.tearDown() }
            recorder.scripted = [ProcessResult(exitCode: 1, stdout: Data(), stderr: Data("no such action item".utf8))]
            let window = try await open(pageBriefing(vault, box, route: nil), width: 1100, height: 700)
            defer { window.close() }
            try await settle(300)
            try #require(try await clickButton("Open action item: Book the room", in: window), "no row to open")
            try await settle(300)
            WindowEvents.press(Self.d, in: window)
            _ = try await waitForMarkDone(recorder)
            try await settle(600)
            var nodes = await AccessibilityTree.nodes(in: try #require(window.contentView))
            try #require(nodes.contains { $0.label == "Previous action item" },
                         "the failed Done closed the page:\n\(nodes.map(\.description).joined(separator: "\n"))")
            try #require(try await clickButton("Back", in: window), "no Back")
            try await settle(600)
            nodes = await AccessibilityTree.nodes(in: try #require(window.contentView))
            let dump = nodes.map(\.description).joined(separator: "\n")
            let selected = ["Reply to Priya", "Book the room", "Call Sam back"].first { text in
                nodes.contains { $0.isSelected && $0.role != "AXButton" && ($0.label.contains(text) || $0.value.contains(text)) }
            }
            #expect(selected == "Book the room", "\(dump)")
        }
    }

    @Test("the bar's Done and Snooze are off while a Done is in flight")
    func theBarIsOffWhileAWriteIsInFlight() async throws {
        try await KeyWindowGate.run {
            let (vault, recorder, box) = try await pageVault()
            defer { vault.tearDown() }
            recorder.onCall = { call in if call.arguments.contains("mark-done") { Thread.sleep(forTimeInterval: 1.5) } }
            let window = try await open(pageBriefing(vault, box, route: .item(Self.replyToPriya)),
                                        width: 1100, height: 700)
            defer { window.close() }
            try await settle(300)
            WindowEvents.press(Self.d, in: window)
            try await settle(300)
            let nodes = await AccessibilityTree.nodes(in: try #require(window.contentView))
            let dump = nodes.map(\.description).joined(separator: "\n")
            #expect(nodes.first { $0.role == "AXButton" && $0.label == "Done" }?.isEnabled == false, "Done is on:\n\(dump)")
            #expect(nodes.first { $0.role == "AXButton" && $0.label == "Snooze" }?.isEnabled == false, "Snooze is on:\n\(dump)")
            try await settle(1800)
        }
    }

    @Test("Esc on the page of an action item a run took out of the day goes Back")
    func escOnAGoneActionItemsPageGoesBack() async throws {
        try await KeyWindowGate.run {
            let (vault, _, box) = try await pageVault()
            defer { vault.tearDown() }
            let window = try await open(pageBriefing(vault, box, route: .item(Self.replyToPriya)),
                                        width: 1100, height: 700)
            defer { window.close() }
            try await settle(300)
            let today = ActionItemsDay.today()
            try "# Day\n\n## 🔴 Urgent\n- [ ] [#IOTA] Book the room\n"
                .write(to: vault.state.actionItemsDirectory
                    .appendingPathComponent("action-items-\(ActionItemsDay.stem(for: today)).md"),
                       atomically: true, encoding: .utf8)
            await vault.state.actionItemsDocumentService.load(date: today)
            try await settle(500)
            var shown = await AccessibilityTree.nodes(in: try #require(window.contentView))
            try #require(shown.shows("#XI7391 is not in today's file."),
                         "the page does not say the action item left:\n\(shown.map(\.description).joined(separator: "\n"))")
            WindowEvents.press(Self.escape, in: window)
            try await settle(600)
            shown = await AccessibilityTree.nodes(in: try #require(window.contentView))
            let dump = shown.map(\.description).joined(separator: "\n")
            #expect(!shown.shows("#XI7391 is not in today's file."), "Esc did nothing; keys on \(responder(window)):\n\(dump)")
            #expect(shown.shows("Book the room"), "the list did not come back:\n\(dump)")
        }
    }

    /// The prototype's `act()`: Done on the page closes it, back to whatever it was opened over.
    @Test("D on a page opened over the Board goes back to the Board")
    func doneOverTheBoardGoesBackToTheBoard() async throws {
        try await KeyWindowGate.run {
            let (vault, recorder, box) = try await pageVault()
            defer { vault.tearDown() }
            vault.state.displayProfileService.currentView = .board
            defer { vault.state.displayProfileService.currentView = .list }
            let window = try await open(pageBriefing(vault, box, route: .item(Self.replyToPriya)),
                                        width: 1100, height: 700)
            defer { window.close() }
            try await settle(300)
            WindowEvents.press(Self.d, in: window)
            #expect(try await waitForMarkDone(recorder) == 1, "D made no mark-done call")
            var shown: [AccessibilityTree.Node] = []
            for _ in 0..<20 {
                shown = await AccessibilityTree.nodes(in: try #require(window.contentView))
                if !shown.contains(where: { $0.role == "AXButton" && $0.label == "Back" }) { break }
                try await settle(100)
            }
            let dump = shown.map(\.description).joined(separator: "\n")
            #expect(!shown.contains { $0.role == "AXButton" && $0.label == "Back" }, "the page is still up:\n\(dump)")
            #expect(shown.shows(BoardView.readOnlyHint), "not back on the Board:\n\(dump)")
        }
    }

    /// A run rewrites the context note with the day file: the open page reads the note again.
    @Test("the context note on an open page follows a run's rewrite")
    func theContextNoteFollowsARewrite() async throws {
        try await KeyWindowGate.run {
            let (vault, _, box) = try await pageVault()
            defer { vault.tearDown() }
            let context = vault.root.appendingPathComponent("action-items/context")
            try FileManager.default.createDirectory(at: context, withIntermediateDirectories: true)
            let note = context.appendingPathComponent("XI7391.md")
            try "Waiting on Sam for the numbers.\n".write(to: note, atomically: true, encoding: .utf8)
            let window = try await open(pageBriefing(vault, box, route: .item(Self.replyToPriya)),
                                        width: 1100, height: 700)
            defer { window.close() }
            try await settle(300)
            var shown = await AccessibilityTree.nodes(in: try #require(window.contentView))
            try #require(shown.shows("Waiting on Sam"), "\(shown.map(\.description).joined(separator: "\n"))")
            try "Sam sent the numbers.\n".write(to: note, atomically: true, encoding: .utf8)
            let today = ActionItemsDay.today()
            try "# Day\n\n## 🔴 Urgent\n- [ ] [#XI7391] Reply to Priya\n  - Sam sent them\n- [ ] [#IOTA] Book the room\n"
                .write(to: vault.state.actionItemsDirectory
                    .appendingPathComponent("action-items-\(ActionItemsDay.stem(for: today)).md"),
                       atomically: true, encoding: .utf8)
            await vault.state.actionItemsDocumentService.load(date: today)
            for _ in 0..<20 {
                shown = await AccessibilityTree.nodes(in: try #require(window.contentView))
                if shown.shows("Sam sent the numbers") { break }
                try await settle(100)
            }
            #expect(shown.shows("Sam sent the numbers"),
                    "the page kept the old note:\n\(shown.map(\.description).joined(separator: "\n"))")
        }
    }
}

/// A probe's own space, top-down from its top-left: the window content's.
/// (SwiftUI's global space starts above it, under the title bar.)
private let probeSpace = "focus-probe"

@MainActor
private final class RowsLog {
    var cursor: UUID?
    var fieldFocused = false
    var editorFocused = false
    var editorText = ""
    /// The first row's frame, in `probeSpace`.
    var firstRow: CGRect?
    var focusField: () -> Void = {}
    var focusEditor: () -> Void = {}
}

/// The Action Items List as `ActionItemsView` wires it: real rows, the
/// list's focus sink and arrow keys, and its `focusCard` through the real
/// `CardClickFocus` (the decision lives there; this only wires it as
/// `ActionItemsView.keyboardContext` does, so a change to that wiring must
/// land here too). Above it, a search field and a text editor standing for
/// another one (the agent prompt, a page's comment box), either of which can
/// hold the keys first.
private struct RowsProbe: View {
    static let tasks: [ActionTask] = (1...3).map { i in
        SmokeFixtures.task(subject: "Row \(i)", body: "Walk Sam through the rollout checklist before Thursday.")
    }

    let log: RowsLog
    @State private var cursor: UUID?
    @State private var search = ""
    @State private var note = ""
    @State private var clickFocus = CardClickFocus()
    @FocusState private var fieldFocused: Bool
    @FocusState private var editorFocused: Bool
    @FocusState private var listFocused: Bool

    var body: some View {
        VStack(spacing: 0) {
            TextField("Search", text: $search).focused($fieldFocused).frame(height: 28)
            TextEditor(text: $note).focused($editorFocused).frame(height: 40)
            ScrollView {
                VStack(spacing: 0) {
                    ForEach(Self.tasks) { task in
                        SmokeFixtures.row(task)
                            .onGeometryChange(for: CGRect.self) { $0.frame(in: .named(probeSpace)) } action: { frame in
                                if task.id == Self.tasks[0].id { log.firstRow = frame }
                            }
                    }
                }
                .padding(16)
            }
            .environment(\.actionItemsKeyboard, ActionItemsKeyboardContext(
                cursorID: cursor,
                ringID: KeyboardListNavigation.ringed(cursor, in: Self.tasks.map(\.id)),
                focusCard: StableAction { id in
                    clickFocus.clicked(id, setCursor: { cursor = $0 }, focusList: { listFocused = true })
                }))
            .environment(\.cardClickFocus, clickFocus)
            .dsFocusContainer($listFocused)
            .keyboardListNavigation(when: listFocused, ids: { Self.tasks.map(\.id) }, selection: $cursor)
        }
        .onAppear {
            clickFocus.start()
            log.focusField = { fieldFocused = true }
            log.focusEditor = { editorFocused = true }
        }
        .onDisappear { clickFocus.stop() }
        .coordinateSpace(.named(probeSpace))
        .onChange(of: cursor) { _, id in log.cursor = id }
        .onChange(of: fieldFocused) { _, focused in log.fieldFocused = focused }
        .onChange(of: editorFocused) { _, focused in log.editorFocused = focused }
        .onChange(of: note) { _, text in log.editorText = text }
    }
}

/// The prompts a test's sender was given.
@MainActor private final class SentPrompts {
    var prompts: [String] = []
}
