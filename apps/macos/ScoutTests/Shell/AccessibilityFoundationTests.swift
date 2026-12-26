import SwiftUI
import Testing
@testable import Scout

/// VoiceOver labels, values, selected state and identifiers for the custom
/// controls and the sidebar (C7). The view tests read the real accessibility
/// tree through `AccessibilityTree`; the rest pin the pure label builders.
@MainActor
@Suite("Accessibility foundation", .serialized)
struct AccessibilityFoundationTests {

    // MARK: - Custom controls, read from the accessibility tree

    @Test("a settings toggle is named by its row and reports On/Off")
    func settingsToggleIsLabelled() async {
        for isOn in [true, false] {
            var value = isOn
            let binding = Binding(get: { value }, set: { value = $0 })
            let nodes = await AccessibilityTree.nodes(of: SettingsCard {
                SettingsRow(title: "Launch Scout at login", help: "Start automatically.") {
                    SettingsToggle(isOn: binding)
                }
            })
            let toggle = nodes.first { $0.label == "Launch Scout at login" }
            #expect(toggle != nil, "no element labelled by the row title:\n\(nodes.map(\.description).joined(separator: "\n"))")
            #expect(toggle?.value == (isOn ? "On" : "Off") || toggle?.value == (isOn ? "1" : "0"),
                    "toggle value is \(toggle?.value ?? "nil")")
        }
    }

    @Test("a settings input is named by its field label, not only its placeholder")
    func settingsInputIsLabelled() async {
        var text = ""
        let binding = Binding(get: { text }, set: { text = $0 })
        // A loaded CI runner can settle the tree before the field takes its
        // label from the environment (it flaked at 7.5–10 s), so read again
        // until the label shows or a generous deadline passes. Each read is a
        // fresh host, so a slow first one doesn't poison the next.
        let deadline = Date().addingTimeInterval(30)
        var nodes: [AccessibilityTree.Node] = []
        repeat {
            nodes = await AccessibilityTree.nodes(of: SettingsField(label: "Linear workspace", help: "Your workspace.") {
                SettingsInput(text: binding, placeholder: "e.g. acme-co")
            })
            if nodes.contains(where: { $0.label == "Linear workspace" }) { break }
            try? await Task.sleep(for: .milliseconds(250))
        } while Date() < deadline
        #expect(nodes.contains { $0.label == "Linear workspace" },
                "\(nodes.map(\.description).joined(separator: "\n"))")
    }

    @Test("the segmented control marks only the chosen segment selected")
    func segmentedControlReportsSelection() async {
        var choice = "Board"
        let binding = Binding(get: { choice }, set: { choice = $0 })
        let nodes = await AccessibilityTree.nodes(of: EditorialSegmentedControl(
            selection: binding,
            options: [("List", "List"), ("Board", "Board"), ("Topics", "Topics")],
            accessibilityLabel: "View"))
        let segments = nodes.filter { ["List", "Board", "Topics"].contains($0.label) }
        #expect(segments.count == 3, "\(nodes.map(\.description).joined(separator: "\n"))")
        #expect(segments.filter(\.isSelected).map(\.label) == ["Board"])
    }

    @Test("the sidebar exposes one identified row per page, with the current page selected")
    func sidebarRowsAreIdentified() async {
        var selection = SidebarItem.schedules
        let binding = Binding(get: { selection }, set: { selection = $0 })
        let nodes = await AccessibilityTree.nodes(
            of: SidebarView(selection: binding, changesBadge: 2, settingsBadge: 1, settingsAttention: true),
            size: CGSize(width: 240, height: 700))
        let ids = Set(nodes.map(\.identifier))
        for item in SidebarItem.allCases {
            #expect(ids.contains(item.accessibilityIdentifier),
                    "missing \(item.accessibilityIdentifier) in:\n\(nodes.map(\.description).joined(separator: "\n"))")
        }
        let changes = nodes.first { $0.identifier == SidebarItem.changes.accessibilityIdentifier }
        #expect(changes?.label == "Changes")
        #expect(changes?.value == "2 need you")
        #expect(SidebarItem.changes.accessibilityIdentifier == "sidebar-changes")
        // Settings isn't a page (UI audit #10): its row opens the ⌘, window,
        // and still says why it needs a look.
        let settings = nodes.first { $0.identifier == SidebarView.settingsRowIdentifier }
        #expect(settings?.label == "Settings")
        #expect(settings?.value == "1 update available, needs attention")
        // The system badge must not be a second element saying "2" on top of
        // the row's own "2 need you".
        let strayBadges = nodes.filter { $0.label == "2" || $0.value == "2" }
        #expect(strayBadges.isEmpty, "badge read twice:\n\(nodes.map(\.description).joined(separator: "\n"))")
    }

    // MARK: - Sidebar and Go menu metadata

    @Test("Go menu numbers count down the sidebar: ⌘N is the Nth row with a key")
    func goShortcutsFollowTheSidebar() {
        let keys = SidebarItem.allCases.compactMap(\.goShortcutKey)
        #expect(Set(keys).count == keys.count, "two pages share a Go shortcut")
        // Down the sidebar, both groups counted, in the order it draws them, skipping the one row without a key.
        let drawn = SidebarItem.groups.flatMap(\.items)
        #expect(drawn == SidebarItem.allCases)
        let keyed = drawn.filter { $0.goShortcutKey != nil }
        for (index, item) in keyed.enumerated() {
            #expect(item.goShortcutKey == Character(String(index + 1)), "\(item.title) is keyed row \(index + 1)")
        }
        // Settings isn't a page: it is the ⌘, window only (UI audit #10).
        #expect(!SidebarItem.allCases.map(\.title).contains("Settings"))
        // Ten pages, keys 1 to 9: the Daily Briefing opens the list, Changes closes it, and Questions,
        // the tenth, has no key (all nine digits are taken, design D8).
        #expect(SidebarItem.allCases.count == 10)
        #expect(keyed.count == 9)
        #expect(SidebarItem.allCases.filter { $0.goShortcutKey == nil } == [.questions])
        #expect(SidebarItem.actionItems.goShortcutKey == "1")
        #expect(SidebarItem.meetings.goShortcutKey == "2")
        #expect(SidebarItem.actionItems.title == "Daily Briefing")
        #expect(SidebarItem.controlCenter.title == "Control Center")
        #expect(SidebarItem.lab.goShortcutKey == "4")
        #expect(SidebarItem.knowledgeBase.goShortcutKey == "5")
        #expect(SidebarItem.changes.goShortcutKey == "9")
        #expect(SidebarItem.changes.title == "Changes")
        #expect(SidebarItem.changes.systemImage == "chart.xyaxis.line")
    }

    @Test("The sidebar's two groups are every page, once, in order")
    func sidebarGroupsCoverEveryPage() {
        #expect(SidebarItem.workPages + SidebarItem.systemPages == SidebarItem.allCases)
    }

    @Test("page titles and identifiers are unique and non-empty")
    func pageMetadataIsUnique() {
        let titles = SidebarItem.allCases.map(\.title)
        let ids = SidebarItem.allCases.map(\.accessibilityIdentifier)
        #expect(Set(titles).count == titles.count && titles.allSatisfy { !$0.isEmpty })
        #expect(Set(ids).count == ids.count && ids.allSatisfy { $0.hasPrefix("sidebar-") })
        #expect(SidebarItem.allCases.allSatisfy { NSImage(systemSymbolName: $0.systemImage, accessibilityDescription: nil) != nil })
    }

    @Test("Meetings follows Questions, at ⌘2")
    func meetingsIsSecond() {
        #expect(SidebarItem.workPages[2] == .meetings)
        #expect(SidebarItem.meetings.goShortcutKey == "2")
        #expect(SidebarItem.meetings.title == "Meetings")
        #expect(SidebarItem.meetings.accessibilityIdentifier == "sidebar-meetings")
    }

    @Test("the Lab row replaces Research at ⌘4")
    func labRowReplacesResearch() {
        #expect(SidebarItem.lab.title == "Lab")
        #expect(SidebarItem.lab.accessibilityIdentifier == "sidebar-lab")
        #expect(SidebarItem.lab.goShortcutKey == "4")
        #expect(SidebarItem.lab.badgeDescription(3) == "3 need you")
        #expect(SidebarItem.lab.badgeDescription(1) == "1 needs you")
        // Exhaustive on purpose: this stops compiling if a Research page comes back.
        for item in SidebarItem.allCases {
            switch item {
            case .controlCenter, .health, .sessions, .actionItems, .questions, .meetings, .schedules, .changes, .lab,
                 .knowledgeBase:
                break
            }
        }
    }

    @Test("the Questions row sits after the Daily Briefing, with no Go key")
    func questionsRow() {
        #expect(Array(SidebarItem.workPages.prefix(3)) == [.actionItems, .questions, .meetings])
        #expect(SidebarItem.questions.title == "Questions")
        #expect(SidebarItem.questions.systemImage == "questionmark.circle")
        #expect(SidebarItem.questions.statusLabel == "questions")
        #expect(SidebarItem.questions.accessibilityIdentifier == "sidebar-questions")
        #expect(SidebarItem.questions.goShortcutKey == nil)
        #expect(SidebarItem.questions.badgeDescription(3) == "3 open")
        #expect(SidebarView.accessibilityValue(for: .questions, badge: 2, attention: false, tabsGated: false) == "2 open")
    }

    @Test("the sidebar shows the open questions on the Questions row")
    func questionsBadgeIsRead() async {
        var selection = SidebarItem.actionItems
        let binding = Binding(get: { selection }, set: { selection = $0 })
        let nodes = await AccessibilityTree.nodes(
            of: SidebarView(selection: binding, questionsBadge: 4), size: CGSize(width: 240, height: 700))
        let row = nodes.first { $0.identifier == SidebarItem.questions.accessibilityIdentifier }
        #expect(row?.label == "Questions")
        #expect(row?.value == "4 open")
    }

    @Test("a sidebar row's spoken value combines badge, attention and the gate")
    func sidebarAccessibilityValue() {
        #expect(SidebarView.accessibilityValue(for: .sessions, badge: 0, attention: false, tabsGated: false) == "")
        #expect(SidebarView.accessibilityValue(for: .sessions, badge: 1, attention: false, tabsGated: false) == "1 needs you")
        #expect(SidebarView.accessibilityValue(for: .sessions, badge: 3, attention: false, tabsGated: false) == "3 need you")
        #expect(SidebarView.accessibilityValue(for: .health, badge: 0, attention: true, tabsGated: true)
                == "needs attention, unavailable until Scout is set up")
        #expect(SidebarView.settingsAccessibilityValue(updates: 2, attention: true) == "2 updates available, needs attention")
        #expect(SidebarView.settingsAccessibilityValue(updates: 0, attention: false) == "")
        #expect(SidebarView.accessibilityValue(for: .lab, badge: 0, attention: false, tabsGated: true)
                == "unavailable until Scout is set up")
        #expect(SidebarView.accessibilityValue(for: .changes, badge: 3, attention: false, tabsGated: false) == "3 need you")
    }

    @Test("the sidebar renders with the native list at every selection and while gated")
    func sidebarRenders() {
        for item in SidebarItem.allCases {
            var selection = item
            let binding = Binding(get: { selection }, set: { selection = $0 })
            ViewHost.render(SidebarView(selection: binding, sessionsBadge: 4, settingsBadge: 1,
                                        settingsAttention: true, tabsGated: item == .lab),
                            size: CGSize(width: 240, height: 700))
        }
    }

    // MARK: - Pure label builders

    @Test("heatmap days read as a date and a run count")
    func heatmapLabels() throws {
        let date = try #require(Calendar(identifier: .gregorian).date(from: DateComponents(year: 2026, month: 11, day: 12)))
        let none = ActivityHeatmapView.accessibilityLabel(date: date, successes: 0, failures: 0)
        #expect(none.hasSuffix(", no runs"))
        #expect(ActivityHeatmapView.accessibilityLabel(date: date, successes: 1, failures: 0).hasSuffix(", 1 run"))
        #expect(ActivityHeatmapView.accessibilityLabel(date: date, successes: 2, failures: 1).hasSuffix(", 3 runs, 1 failed"))
    }

    @Test("a schedule's days read as day names")
    func weekdayLabels() {
        #expect(WeekdaysFormatter.accessibilityLabel(for: ["Fri", "Mon", "Wed"]) == "Runs Monday, Wednesday, Friday")
        #expect(WeekdaysFormatter.accessibilityLabel(for: ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]) == "Runs every day")
        #expect(WeekdaysFormatter.accessibilityLabel(for: []) == "No run days")
    }

    @Test("the link graph lists its notes for VoiceOver, centre first then by links")
    func graphAccessibleNodes() {
        let graph = KBGraph(
            nodes: [
                KBGraphNode(id: "a.md", label: "Alpha", group: KBEntityGroup.allCases[0], degree: 1, isCenter: false),
                KBGraphNode(id: "b.md", label: "Beta", group: KBEntityGroup.allCases[0], degree: 5, isCenter: false),
                KBGraphNode(id: "c.md", label: "Center", group: KBEntityGroup.allCases[0], degree: 2, isCenter: true),
            ],
            edges: [])
        let ordered = KBMapPayload.accessibleNodes(graph).map(\.label)
        #expect(ordered == ["Center", "Beta", "Alpha"])
        #expect(KBMapPayload.accessibilityLabel(for: graph.nodes[2]) == "Center, this note, 2 links")
        #expect(KBMapPayload.accessibilityLabel(for: graph.nodes[0]) == "Alpha, 1 link")
    }
}
