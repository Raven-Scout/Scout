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
    @Test func anOpenRowOffersDoneSnoozeCopyAndAnAgent() {
        let task = SmokeFixtures.task()
        #expect(ActionItemRow.quickActions(for: task) == [.done, .snooze, .copy, .agent])
    }

    @Test func aSnoozedRowOffersTheSame() {
        // No Unsnooze: the engine has no command for it. Snooze again changes the date.
        let task = SmokeFixtures.task(snoozedUntil: SmokeFixtures.day.addingTimeInterval(86_400))
        #expect(ActionItemRow.quickActions(for: task) == [.done, .snooze, .copy, .agent])
    }

    @Test func aDoneRowOffersReopen() {
        let task = SmokeFixtures.task(done: true)
        #expect(ActionItemRow.quickActions(for: task) == [.reopen])
    }

    @Test func copyAndTheAgentNeedNoWrites() {
        #expect(!ActionItemRow.QuickAction.copy.needsWrites)
        #expect(!ActionItemRow.QuickAction.agent.needsWrites)
        #expect(ActionItemRow.QuickAction.done.needsWrites)
        #expect(ActionItemRow.QuickAction.snooze.needsWrites)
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

    @Test func quickActionsKeepTheirAccessibleLabels() async throws {
        let nodes = try await rowNodes([:])
        for label in ["Mark done: Review the draft", "Snooze: Review the draft", "Copy this action item", "Start an agent session"] {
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
            for (stored, label) in [(nil, "Claude Code in a terminal"),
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
}
