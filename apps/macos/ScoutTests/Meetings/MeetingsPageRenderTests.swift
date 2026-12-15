import AppKit
import SwiftUI
import Testing
@testable import Scout

/// The Meetings page read from the rendered tree, on a temporary vault with the meetings registry and folders
/// of the catalog's tests, today fixed at 2026-12-08 (UTC).
@MainActor
@Suite("Meetings page render", .serialized)
struct MeetingsPageRenderTests {
    private static let calendar: Calendar = {
        var c = Calendar(identifier: .gregorian)
        c.timeZone = TimeZone(identifier: "UTC")!
        return c
    }()

    /// Noon on 2026-12-08, UTC.
    private static let now = Date(timeIntervalSince1970: 1_796_731_200)

    private static let registry = """
        # Meetings

        ## Active Recurring Meetings

        | Meeting | Space | Calendar match |
        |---------|-------|----------------|
        | [[platform-standup\\|Platform standup]] | work | platform standup |
        | [[board-call]] | svj | board call |
        """

    private static func meeting(_ title: String, date: String, time: String) -> String {
        "# \(title) \u{2014} \(date)\n\n**Time:** \(time)\n**Attendees:** Alex, Priya\n\n## Prep\n\n"
            + "### Suggested Talking Points\n- Release plan\n\n## Notes\n\n- Sam owns the rota\n"
    }

    private func write(_ text: String, to path: String, in vault: SmokeVault) throws {
        let url = vault.root.appendingPathComponent(path)
        try FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
        try Data(text.utf8).write(to: url)
    }

    /// The catalog tests' standard layout: platform-standup (home, 12-01, 12-08 at 09:30), priya-1-1 (12-08 at
    /// 11:00, no home file, so named by its slug) and board-call registered with no folder. `today: false` leaves out the 12-08 files.
    private func vault(meetings: Bool = true, today: Bool = true) async throws -> SmokeVault {
        let vault = try SmokeVault()
        guard meetings else { return vault }
        try write(Self.registry, to: "knowledge-base/meetings.md", in: vault)
        try write("# Platform standup\n", to: "knowledge-base/work/meetings/platform-standup/platform-standup.md",
                  in: vault)
        try write(Self.meeting("Platform standup", date: "2026-12-01", time: "09:30"),
                  to: "knowledge-base/work/meetings/platform-standup/2026-12-01.md", in: vault)
        if today {
            try write(Self.meeting("Platform standup", date: "2026-12-08", time: "09:30"),
                      to: "knowledge-base/work/meetings/platform-standup/2026-12-08.md", in: vault)
            try write(Self.meeting("Priya 1:1", date: "2026-12-08", time: "11:00"),
                      to: "knowledge-base/personal/meetings/priya-1-1/2026-12-08.md", in: vault)
        } else {
            try write(Self.meeting("Priya 1:1", date: "2026-11-24", time: "11:00"),
                      to: "knowledge-base/personal/meetings/priya-1-1/2026-11-24.md", in: vault)
        }
        return vault
    }

    private func view(_ vault: SmokeVault, route: BriefingRoute? = nil, now: @escaping () -> Date = { Self.now },
                      dayTick: DayTick = .shared) -> some View {
        MeetingsView(scoutDirectory: vault.state.scoutDirectory, startingRoute: route, homeRequest: 0,
                     now: now, dayTick: dayTick)
            .environment(\.locale, Locale(identifier: "en_US"))
            .environment(\.calendar, Self.calendar)
            .environmentObject(vault.state.vaultUndo)
            .environmentObject(vault.state.knowledgeBaseService)
            .environmentObject(vault.state.knowledgeBaseWriterBox)
    }

    private func nodes(_ vault: SmokeVault, route: BriefingRoute? = nil,
                       until condition: @escaping ([AccessibilityTree.Node]) -> Bool) async
        -> [AccessibilityTree.Node] {
        let tree = await LiveAccessibilityTree(view(vault, route: route), size: CGSize(width: 1280, height: 860))
        defer { tree.close() }
        return await tree.nodes(until: condition, timeout: .seconds(10))
    }

    /// The clock a test moves: `now` reads it.
    private final class Clock { var date = MeetingsPageRenderTests.now }

    private func dump(_ nodes: [AccessibilityTree.Node]) -> String { nodes.map(\.description).joined(separator: "\n") }

    /// Every label or value, in tree order.
    private func texts(_ nodes: [AccessibilityTree.Node]) -> [String] {
        nodes.flatMap { [$0.label, $0.value] }.filter { !$0.isEmpty }
    }

    @Test func theListShowsTodayAndSeries() async throws {
        let vault = try await vault(); defer { vault.tearDown() }
        let nodes = await nodes(vault) { $0.shows("Tue, Dec 1") }
        let dump = dump(nodes)
        for text in ["Meetings", MeetingsView.subtitle, "TODAY", "09:30", "11:00", "prep ready", "SERIES",
                     "Platform standup", "2 meetings", "matches \"platform standup\"", "board-call", "0 meetings",
                     "priya-1-1", "Today 09:30", "Today 11:00", "Tue, Dec 1", "Work", "Personal", "Svj"] {
            #expect(nodes.shows(text), "\(text) missing:\n\(dump)")
        }
        let all = texts(nodes)
        let today = try #require(all.firstIndex(of: "TODAY"), "\(dump)")
        #expect(all[today...].dropFirst().first == "2", "Today's count:\n\(dump)")
        let series = try #require(all.firstIndex(of: "SERIES"), "\(dump)")
        #expect(all[series...].dropFirst().first == "3", "the series count:\n\(dump)")
        // Today's rows come before the series, the earlier day after today's row in its series.
        let todayRow = try #require(all.firstIndex { $0.contains("Today 09:30") }, "\(dump)")
        let earlier = try #require(all.firstIndex { $0.contains("Tue, Dec 1") }, "\(dump)")
        #expect(series < todayRow && todayRow < earlier, "\(dump)")
        // A series without dated files is shut: nothing opens it by default.
        #expect(!nodes.shows(MeetingsView.noFilesLine), "\(dump)")
    }

    @Test func theSpaceFilterShowsWithTwoSpaces() async throws {
        let vault = try await vault(); defer { vault.tearDown() }
        let nodes = await nodes(vault) { $0.shows("Tue, Dec 1") }
        for title in ["All", "Work", "Personal", "Svj"] {
            #expect(nodes.contains { $0.role == "AXButton" && $0.label == title }, "\(title):\n\(dump(nodes))")
        }

        let single = try SmokeVault(); defer { single.tearDown() }
        try write(Self.meeting("Platform standup", date: "2026-12-01", time: "09:30"),
                  to: "knowledge-base/work/meetings/platform-standup/2026-12-01.md", in: single)
        let one = await self.nodes(single) { $0.shows("platform-standup") }
        #expect(one.shows("Tue, Dec 1") == false, "the closed series showed its rows:\n\(dump(one))")
        #expect(one.shows("platform-standup"), "\(dump(one))")
        #expect(!one.contains { $0.role == "AXButton" && $0.label == "All" }, "one space has a switch:\n\(dump(one))")
    }

    @Test func anEmptyVaultSaysSo() async throws {
        let vault = try await vault(meetings: false); defer { vault.tearDown() }
        let line = "Scout tracks no meetings yet. A briefing run adds a series when a recurring meeting is on your calendar."
        let nodes = await nodes(vault) { $0.shows(line) }
        #expect(nodes.shows(line), "\(dump(nodes))")
        #expect(!nodes.shows("TODAY"), "\(dump(nodes))")
    }

    @Test func aDayWithoutMeetingsSaysSo() async throws {
        let vault = try await vault(today: false); defer { vault.tearDown() }
        let nodes = await nodes(vault) { $0.shows("No tracked meetings in this space today.") }
        #expect(nodes.shows("No tracked meetings in this space today."), "\(dump(nodes))")
        #expect(nodes.shows("SERIES"), "\(dump(nodes))")
    }

    /// Status is the rail row's (Decision 14): a meeting page opened here shows none, even while the window's
    /// Daily Briefing holds today's file with a Meetings row whose Prep link opens this meeting.
    @Test func aMeetingPageFromMeetingsShowsNoStatus() async throws {
        let vault = try await vault(); defer { vault.tearDown() }
        let day = "# Day\n\n## 📅 Meetings\n\n| Time | Meeting | Prep | Status |\n|------|---------|------|--------|\n"
            + "| 09:30 | Platform standup | [[platform-standup/2026-12-08|prep]] | in progress |\n"
        try day.write(to: vault.state.actionItemsDirectory.appendingPathComponent("action-items-2026-12-08.md"),
                      atomically: true, encoding: .utf8)
        await vault.state.actionItemsDocumentService.load(date: Self.now)
        guard case .loaded(let doc) = vault.state.actionItemsDocumentService.state else {
            Issue.record("the day did not load"); return
        }
        #expect(!ActionItemsView.meetingRows(doc.sections).isEmpty, "the day has no Meetings row")
        let path = "knowledge-base/work/meetings/platform-standup/2026-12-08.md"
        let ref = MeetingRef(target: path, name: "Platform standup", time: "09:30", status: nil)
        // As in the window: the Daily Briefing's document is in the environment.
        let tree = await LiveAccessibilityTree(
            view(vault, route: .meeting(ref)).environmentObject(vault.state.actionItemsDocumentService),
            size: CGSize(width: 1280, height: 860))
        defer { tree.close() }
        let nodes = await tree.nodes(until: { $0.shows("Suggested Talking Points") }, timeout: .seconds(10))
        let dump = dump(nodes)
        #expect(nodes.shows("Suggested Talking Points"), "\(dump)")
        #expect(!nodes.shows("in progress"), "the rail row's Status leaked:\n\(dump)")
        #expect(!nodes.shows("Status"), "\(dump)")
    }

    /// At midnight (`DayTick`) today moves: yesterday's meetings leave Today (and their series, with no meeting
    /// today any more, shut).
    @Test func todayFollowsTheDay() async throws {
        let vault = try await vault(); defer { vault.tearDown() }
        let clock = Clock()
        let center = NotificationCenter()
        let tree = await LiveAccessibilityTree(view(vault, now: { clock.date }, dayTick: DayTick(center: center)),
                                               size: CGSize(width: 1280, height: 860))
        defer { tree.close() }
        let before = await tree.nodes(until: { $0.shows("Today 09:30") }, timeout: .seconds(10))
        #expect(before.shows("Today 09:30"), "\(dump(before))")
        clock.date = Self.now.addingTimeInterval(24 * 3600)
        center.post(name: .NSCalendarDayChanged, object: nil)
        let after = await tree.nodes(until: { $0.shows(MeetingsView.noneTodayLine) }, timeout: .seconds(10))
        let dump = dump(after)
        #expect(after.shows(MeetingsView.noneTodayLine), "\(dump)")
        #expect(!after.shows("Today 09:30"), "\(dump)")
        #expect(!after.shows("Today 11:00"), "\(dump)")
    }

    @Test func aMeetingPageFromMeetingsHasItsOwnCrumbs() async throws {
        let vault = try await vault(); defer { vault.tearDown() }
        let path = "knowledge-base/work/meetings/platform-standup/2026-12-08.md"
        let ref = MeetingRef(target: path, name: "Platform standup", time: "09:30", status: nil)
        let nodes = await nodes(vault, route: .meeting(ref)) { $0.shows("Suggested Talking Points") }
        let dump = dump(nodes)
        let crumbs = nodes.filter { $0.role == "AXStaticText" || $0.role == "AXButton" }
            .map { $0.label.isEmpty ? $0.value : $0.label }
        let root = try #require(crumbs.firstIndex(of: "Meetings"), "\(dump)")
        let name = try #require(crumbs[root...].firstIndex(of: "Platform standup"), "\(dump)")
        #expect(crumbs[name...].contains("Today"), "\(dump)")
        #expect(!crumbs.contains("Daily Briefing"), "\(dump)")
        #expect(!crumbs.contains("Meetings today"), "\(dump)")
        // The list under the page is hidden from VoiceOver.
        #expect(!nodes.shows("SERIES"), "\(dump)")
    }
}
