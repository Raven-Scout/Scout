import AppKit
import Foundation
import SwiftUI
import Testing
@testable import Scout

/// The rules of a row in the Daily Briefing's List: which quick actions it offers, what a tap does, and
/// what compact density leaves out. How it looks is pinned by the render tests (`TabViewSmokeTests`).
@MainActor
@Suite("Action item row")
struct ActionItemRowTests {
    @Test func anOpenRowOffersDoneSnoozeCopyCommentAndAnAgent() {
        let task = SmokeFixtures.task()
        #expect(ActionItemRow.quickActions(for: task) == [.done, .snooze, .copy, .comment, .agent])
    }

    @Test func aSnoozedRowOffersTheSame() {
        // No Unsnooze: the engine has no command for it. Snooze again changes the date.
        let task = SmokeFixtures.task(snoozedUntil: SmokeFixtures.day.addingTimeInterval(86_400))
        #expect(ActionItemRow.quickActions(for: task) == [.done, .snooze, .copy, .comment, .agent])
    }

    @Test func anUntaggedDoneRowOffersOnlyReopen() {
        let task = SmokeFixtures.task(done: true, subject: "Reply to Priya")
        #expect(ActionItemRow.quickActions(for: task) == [.reopen])
    }

    @Test func copyAndTheAgentNeedNoWrites() {
        #expect(!ActionItemRow.QuickAction.copy.needsWrites)
        #expect(!ActionItemRow.QuickAction.agent.needsWrites)
        #expect(ActionItemRow.QuickAction.done.needsWrites)
        #expect(ActionItemRow.QuickAction.snooze.needsWrites)
        #expect(ActionItemRow.QuickAction.comment.needsWrites)
        #expect(ActionItemRow.QuickAction.reopen.needsWrites)
    }

    @Test func compactHidesTheSummary() {
        #expect(ActionItemRow.showsSummary(.comfortable))
        #expect(!ActionItemRow.showsSummary(.compact))
    }

    @Test func workstreamNamesAreReadOnceByTag() {
        let topics = [
            TopicMeta(tag: "BBBB", title: "Release train", session: nil, summary: nil, customTitle: nil),
            TopicMeta(tag: "Ntx", title: "  ", session: nil, summary: nil, customTitle: nil),
            TopicMeta(tag: "IOTA", title: "Old name", session: nil, summary: nil, customTitle: "Room bookings"),
        ]
        // A blank name is no name; the user's name wins; keys are upper-cased as rows look them up.
        #expect(ActionItemRow.workstreamNames(topics) == ["BBBB": "Release train", "IOTA": "Room bookings"])
    }

    @Test func aTapOpensUnlessSelecting() {
        #expect(ActionItemRow.tap(selecting: false) == .open)
        #expect(ActionItemRow.tap(selecting: true) == .toggleSelection)
    }

    private func rowNodes(_ changes: [String: DayChange], body: String = "", day: Date? = nil,
                         spaces: [String: String] = [:], spaceOptions: [String] = [],
                         workstreamName: String? = nil) async throws -> [AccessibilityTree.Node] {
        let text = "# Day\n## 🟡 To Do\n- [ ] [#XI7391] Review the draft" + body
        let doc = try ActionItemsParser.parse(text: text,
            sourceURL: URL(fileURLWithPath: "/tmp/action-items-2026-12-08.md"), sourceBytes: text.utf8.count)
        let task = try #require(doc.sections.first?.tasks.first)
        let nodes = await AccessibilityTree.nodes(of:
            ActionItemRow(task: task, kind: .todo, displayedDate: SmokeFixtures.day,
                          scoutDirectory: URL(fileURLWithPath: "/tmp"), selection: nil,
                          workstreamName: workstreamName,
                          onOp: { _ in }, open: {})
                .environment(\.briefingRowFacts, BriefingRowFacts(changes: changes, day: day, spaces: spaces, spaceOptions: spaceOptions))
                .environment(\.calendar, BriefingNoteWindow.calendar)
                .environment(\.locale, Locale(identifier: "en_US")))
        return nodes
    }

    private func rowText(_ changes: [String: DayChange], body: String = "", day: Date? = nil,
                         spaces: [String: String] = [:], spaceOptions: [String] = [],
                         workstreamName: String? = nil) async throws -> String {
        let nodes = try await rowNodes(changes, body: body, day: day, spaces: spaces,
                                       spaceOptions: spaceOptions, workstreamName: workstreamName)
        return nodes.map { $0.label + " " + $0.value }.joined(separator: "\n")
    }

    @Test func aRowShowsItsDueLabel() async throws {
        let day = BriefingNoteWindow.calendar.date(from: DateComponents(year: 2026, month: 12, day: 11))!
        let text = try await rowText([:], body: " \u{2014} due 2026-12-18", day: day)
        #expect(text.contains("Due Fri 18 Dec"))
        let outsideBriefing = try await rowText([:], body: " \u{2014} due 2026-12-18")
        #expect(!outsideBriefing.contains("Due Fri 18 Dec"))
    }

    @Test func aNewRowSaysNewToday() async throws {
        let text = try await rowText(["XI7391": .new])
        #expect(text.contains("New today"))
        #expect(!text.contains("Changed today"))
        let plain = try await rowText([:])
        #expect(plain.contains("Review the draft"))
        #expect(!plain.contains("New today"))
        #expect(!plain.contains("Changed today"))
    }

    @Test func aChangedRowSaysChangedToday() async throws {
        let text = try await rowText(["XI7391": .changed])
        #expect(text.contains("Changed today"))
        #expect(!text.contains("New today"))
    }

}

extension ActionItemRowTests {
    @Test func aRowShowsItsExplicitSpace() async throws {
        let text = try await rowText([:], spaces: ["XI7391": "svj"], spaceOptions: ["svj"])
        #expect(text.contains("Space Svj"))
        #expect(!text.contains("#XI7391"), "The action-item tag belongs in the agent bar, not the meta line")
    }

    @Test func aRowWithoutSpaceHasNoChip() async throws {
        let text = try await rowText([:], spaceOptions: ["work", "svj"])
        #expect(!text.contains("Space Svj"))
        #expect(!text.contains("Space Work"))
    }
}

extension ActionItemRowTests {
    @Test func theSpaceControlNeedsMultipleSpaces() async {
        let multiple = await AccessibilityTree.nodes(of:
            FilterChipsView(filter: .constant(.default))
                .environment(\.briefingRowFacts, BriefingRowFacts(spaceOptions: ["work", "svj"])))
        #expect(multiple.shows("All spaces"))
        #expect(multiple.shows("Work"))
        #expect(multiple.shows("Svj"))
        let single = await AccessibilityTree.nodes(of:
            FilterChipsView(filter: .constant(.default))
                .environment(\.briefingRowFacts, BriefingRowFacts(spaceOptions: ["svj"])))
        #expect(!single.shows("All spaces"))
    }
}

extension ActionItemRowTests {
    @Test func metaFactsFollowPrototypeOrderWithEachFactMissing() async throws {
        let day = BriefingNoteWindow.calendar.date(from: DateComponents(year: 2026, month: 12, day: 11))!
        let labels = ["Space Work", "Release train", "Due Fri 18 Dec", "New today"]
        for missing in -1..<4 {
            let text = try await rowText(missing == 3 ? [:] : ["XI7391": .new],
                body: (missing == 2 ? "" : " \u{2014} due 2026-12-18")
                    + (missing == 1 ? "" : "\n  - Topic: #IOTA"), day: day,
                spaces: missing == 0 ? [:] : ["XI7391": "work"],
                workstreamName: "Release train")
            var previous = text.startIndex
            for (index, label) in labels.enumerated() {
                if index == missing {
                    #expect(!text.contains(label))
                } else {
                    let range = try #require(text.range(of: label))
                    #expect(range.lowerBound >= previous, "Meta out of order: \(text)")
                    previous = range.upperBound
                }
            }
            #expect(!text.contains("#XI7391"))
            #expect(!text.contains(" · "))
        }
    }

    @Test func aWorkstreamNameWinsAndItsTagIsTheFallback() async throws {
        let named = try await rowText([:], body: "\n  - Topic: #IOTA", workstreamName: "Release train")
        #expect(named.contains("Release train"))
        #expect(!named.contains("#IOTA"))
        let fallback = try await rowText([:], body: "\n  - Topic: #IOTA")
        #expect(fallback.contains("#IOTA"))
    }

    @Test func referenceKindsRenderTheirGlyphs() async throws {
        let text = try await rowText([:], body: "\n  - Refs: [[people/priya|Priya]] · [[work/notes/review|Review note]] · PROJ-1234 · https://github.com/example-org/repo/pull/12 · https://acme-co.slack.com/archives/C0123456789/p1700000000000000 · #IOTA · a link · https://example.com/review")
        for label in ["@ Priya", "▤ Review note", "◆ Linear", "⑂ 1 PR", "# Slack", "↔ #IOTA", "· a link", "↗ example.com"] {
            #expect(text.contains(label), "Missing \(label): \(text)")
        }
    }

    @Test func referencesExposeButtonsButPlainTextDoesNot() async throws {
        let nodes = try await rowNodes([:], body: "\n  - Refs: https://github.com/example-org/repo/pull/12 · https://example.com/review · a link")
        let buttons = nodes.filter { $0.role == "AXButton" }.map(\.label)
        for label in ["⑂ 1 PR", "⑂ example-org/repo", "↗ example.com"] {
            #expect(buttons.contains(label))
        }
        #expect(!buttons.contains("· a link"))
    }

    @Test func groupedReferencesNameTheMenu() async throws {
        let nodes = try await rowNodes([:], body: "\n  - Refs: https://github.com/example-org/repo/pull/12 · https://github.com/example-org/repo/pull/13")
        #expect(nodes.contains { $0.label == "Choose a link from 2 PRs" })
    }

    @Test func quickActionsKeepTheirAccessibleLabels() async throws {
        let nodes = try await rowNodes([:])
        for label in ["Mark done: Review the draft", "Snooze: Review the draft", "Copy this action item",
                      "Comment", "Start an agent session"] {
            #expect(nodes.contains { $0.role == "AXButton" && $0.label == label })
        }
    }

    @Test func agentBarExposesTagPromptLauncherAndStart() async throws {
        let nodes = await AccessibilityTree.nodes(of:
            PromptBox(context: { "Review the draft" }, session: nil,
                      scoutDirectory: URL(fileURLWithPath: "/tmp"), isOpen: .constant(true), tag: "XI7391"))
        #expect(nodes.shows("#XI7391"))
        // A placeholder is not in the accessibility tree; the field itself is.
        #expect(nodes.contains { $0.role == "AXTextField" })
        #expect(nodes.shows("Where to start the session"))
        #expect(nodes.contains { $0.role == "AXButton" && $0.label == "Start" && $0.isEnabled })
        #expect(!nodes.shows("Send"))
        #expect(!nodes.shows("↵"))
        #expect(!nodes.shows("sparkle"))
    }

    @Test func agentLauncherDefaultsToTerminalAndKeepsStoredChoices() async throws {
        try await KeyWindowGate.run {
            let defaults = UserDefaults.standard
            let key = "briefingAgentLauncher"
            let previous = defaults.object(forKey: key)
            defer {
                if let previous { defaults.set(previous, forKey: key) }
                else { defaults.removeObject(forKey: key) }
            }
            for (stored, label) in [(nil, "Claude Desktop - new Claude Code session"),
                                    ("session", "This action item's session"),
                                    ("chat", "Claude Desktop - new Chat"),
                                    ("code", "Claude Desktop - new Claude Code session"),
                                    ("cowork", "Claude Desktop - new Cowork task"),
                                    ("cli", "Claude Code in a terminal")] as [(String?, String)] {
                if let stored { defaults.set(stored, forKey: key) }
                else { defaults.removeObject(forKey: key) }
                let nodes = await AccessibilityTree.nodes(of:
                    PromptBox(context: { "Review the draft" }, session: nil,
                              scoutDirectory: URL(fileURLWithPath: "/tmp"), isOpen: .constant(true), tag: "XI7391"))
                let picker = try #require(nodes.first { $0.role == "AXPopUpButton" })
                #expect(picker.label == "Where to start the session")
                #expect(picker.value == label)
                #expect(defaults.string(forKey: key) == stored, "Rendering must not overwrite a saved choice")
            }
        }
    }

    @Test func anEmptyAgentPromptStartsWithTheActionItemContext() async throws {
        try await KeyWindowGate.run {
            let defaults = UserDefaults.standard
            let key = "briefingAgentLauncher"
            let previous = defaults.object(forKey: key)
            defaults.set("session", forKey: key)
            defer {
                if let previous { defaults.set(previous, forKey: key) }
                else { defaults.removeObject(forKey: key) }
            }
            var sent: [String] = []
            let host = NSHostingView(rootView:
                PromptBox(context: { "Review the draft for #XI7391" }, session: nil,
                          scoutDirectory: URL(fileURLWithPath: "/tmp"), isOpen: .constant(true), tag: "XI7391")
                    .environment(\.promptSender, { prompt, _, _, _ in
                        sent.append(prompt)
                        return "Sent to Claude"
                    }))
            host.frame = CGRect(x: 0, y: 0, width: 900, height: 100)
            let window = NSWindow(contentRect: host.frame, styleMask: [.titled, .resizable],
                                  backing: .buffered, defer: false)
            window.isReleasedWhenClosed = false
            window.contentView = host
            defer { window.contentView = nil }
            #expect(await AccessibilityTree.press("briefing-agent-start", in: host))
            for _ in 0..<20 {
                if !sent.isEmpty { break }
                try await Task.sleep(for: .milliseconds(50))
            }
            #expect(sent == ["Review the draft for #XI7391"])
        }
    }

    @Test func trailingLinkedNoteIsNotInTheRowSummary() async throws {
        let text = try await rowText([:], body: " \u{2014} Needs review -> [[work/notes/review|Review note]]")
        #expect(text.contains("Needs review"))
        #expect(!text.contains("->"))
        #expect(!text.contains("Review note"))
    }

    @Test func openingTheAgentBarPreservesRowHeightsAndTheNextRowFrame() async throws {
        try await KeyWindowGate.run {
            let log = RowAgentTestLog()
            let window = try await rowAgentWindow(log)
            defer {
                window.contentView = nil
                window.close()
            }
            let host = try #require(window.contentView)
            _ = await AccessibilityTree.nodes(in: host)
            try #require(log.frames.count == 2)
            let first = try #require(log.frames[RowAgentTestProbe.tasks[0].id])
            let next = try #require(log.frames[RowAgentTestProbe.tasks[1].id])
            try #require(first.height > 0 && next.height > 0)
            log.open(RowAgentTestProbe.tasks[0].id)
            let shown = await AccessibilityTree.nodes(in: host)
            #expect(log.frames[RowAgentTestProbe.tasks[0].id] == first)
            #expect(log.frames[RowAgentTestProbe.tasks[1].id] == next)
            #expect(shown.shows("#XI7391"))
            #expect(shown.contains { $0.role == "AXTextField" })
            #expect(shown.contains { $0.role == "AXPopUpButton" && $0.label == "Where to start the session" })
            #expect(shown.contains { $0.role == "AXButton" && $0.label == "Start" && $0.isEnabled })
            let bar = try #require(shown.element("briefing-row-agent-bar"))
            #expect(bar.frame.width > 0)
            // The prototype places a narrow bar at the trailing actions. It overlaps the next row's
            // trailing control, while that row's title can remain visible to the left of the bar.
            let nextChevron = try #require(shown.first { $0.label == "Open action item: Book the room" })
            #expect(bar.frame.intersects(nextChevron.frame))
            log.open(nil)
            let closed = await AccessibilityTree.nodes(in: host)
            #expect(!closed.contains { $0.role == "AXTextField" })
            #expect(log.frames[RowAgentTestProbe.tasks[0].id] == first)
            #expect(log.frames[RowAgentTestProbe.tasks[1].id] == next)
        }
    }

    @Test func theLastRowsAgentBarExtendsPastTheClippedSurfaceOverTheNextHeading() async throws {
        try await KeyWindowGate.run {
            let log = RowAgentTestLog()
            let window = try await rowAgentWindow(log)
            defer {
                window.contentView = nil
                window.close()
            }
            let host = try #require(window.contentView)
            _ = await AccessibilityTree.nodes(in: host)
            try #require(log.frames.count == 2)
            let before = log.frames
            log.open(RowAgentTestProbe.tasks[1].id)
            let shown = await AccessibilityTree.nodes(in: host)
            let bar = try #require(shown.element("briefing-row-agent-bar"))
            let heading = try #require(shown.first { $0.label == "Watching" || $0.value == "Watching" })
            #expect(bar.frame.intersects(heading.frame))
            #expect(log.frames == before)
            #expect(shown.contains { $0.role == "AXPopUpButton" })
            #expect(shown.contains { $0.role == "AXButton" && $0.label == "Start" })
        }
    }

    private func rowAgentWindow(_ log: RowAgentTestLog) async throws -> NSWindow {
        let size = CGSize(width: 900, height: 420)
        let window = NSWindow(contentRect: CGRect(origin: .zero, size: size), styleMask: [.titled, .resizable],
                              backing: .buffered, defer: false)
        window.isReleasedWhenClosed = false
        window.contentView = NSHostingView(rootView: RowAgentTestProbe(log: log).frame(width: size.width, height: size.height))
        window.makeKeyAndOrderFront(nil)
        try await Task.sleep(for: .milliseconds(400))
        return window
    }

}

/// A real, clipped row surface in a scroll view, using the production overlay view. Geometry is
/// recorded outside SwiftUI state, as in RowsProbe; opening the bar cannot alter the measurements.
@MainActor
final class RowAgentTestLog {
    var frames: [UUID: CGRect] = [:]
    var open: (UUID?) -> Void = { _ in }
    var scrollToBottom: () -> Void = { }
    var scrollPastRows: () -> Void = { }
    var scrollToTop: () -> Void = { }
    var openedPage: UUID?
    var writes: [WriteOp] = []
    var writeError: ActionItemsWriterError?
}

struct RowAgentTestProbe: View {
    static let tasks: [ActionTask] = {
        let text = "# Day\n## 🔴 Urgent\n- [ ] [#XI7391] Reply to Priya\n- [ ] [#IOTA] Book the room\n"
        return try! ActionItemsParser.parse(text: text,
            sourceURL: URL(fileURLWithPath: "/tmp/action-items-2026-12-11.md"),
            sourceBytes: text.utf8.count).sections.flatMap(\.tasks)
    }()
    let log: RowAgentTestLog
    var scoutDirectory = URL(fileURLWithPath: "/tmp")
    var topInset: CGFloat = 0
    var bottomInset: CGFloat = 0
    var liveActions = true
    @State private var active: RowBar?

    var body: some View {
        ScrollViewReader { proxy in
            ScrollView {
                VStack(spacing: 0) {
                    Color.clear.frame(height: topInset)
                    VStack(spacing: 0) {
                        ForEach(Self.tasks) { task in
                            ActionItemRow(task: task, kind: .urgent, displayedDate: SmokeFixtures.day,
                                          scoutDirectory: scoutDirectory, selection: nil,
                                          onOp: { op in
                                              log.writes.append(op)
                                              if let error = log.writeError { throw error }
                                          }, open: { log.openedPage = task.id })
                                .environment(\.actionItemsKeyboard, ActionItemsKeyboardContext(
                                    cursorID: liveActions ? task.id : nil))
                                .id(task.id)
                                .onGeometryChange(for: CGRect.self) { $0.frame(in: .named("row-agent-test")) } action: {
                                    log.frames[task.id] = $0
                                }
                        }
                    }
                    .clipShape(RoundedRectangle(cornerRadius: 12))
                    .editorialCard(padding: 0, cornerRadius: 12)
                    Text("Watching").font(DS.font(.headline)).frame(height: 32)
                    Color.clear.frame(height: bottomInset)
                        .id("after-rows")
                }
                .padding(16)
            }
            .environment(\.rowBar, $active)
            .overlayPreferenceValue(RowAgentAnchorKey.self, alignment: .topLeading) { anchors in
                RowAgentOverlay(active: $active, anchors: anchors)
            }
            .onAppear {
                log.open = { id in active = id.map { .agent($0) } }
                log.scrollToBottom = { proxy.scrollTo(Self.tasks[1].id, anchor: .bottom) }
                log.scrollPastRows = { proxy.scrollTo("after-rows", anchor: .bottom) }
                log.scrollToTop = { proxy.scrollTo(Self.tasks[0].id, anchor: .top) }
            }
        }
        .coordinateSpace(.named("row-agent-test"))
        .environment(\.calendar, BriefingNoteWindow.calendar)
        .environment(\.locale, Locale(identifier: "en_US"))
    }
}
