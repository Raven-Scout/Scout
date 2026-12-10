import Testing
import Foundation
@testable import Scout

/// A temporary vault with a meetings registry and two spaces' meetings folders, removed when the test ends.
private final class MeetingsVault {
    let root: URL

    init(registry: String? = MeetingsVault.registry) throws {
        root = FileManager.default.temporaryDirectory
            .appendingPathComponent("meetings-catalog-\(UUID().uuidString)", isDirectory: true)
        if let registry { try write(registry, to: "knowledge-base/meetings.md") }
    }

    deinit { try? FileManager.default.removeItem(at: root) }

    static let registry = """
        # Meetings

        ## Active Recurring Meetings

        | Meeting | Space | Calendar match |
        |---------|-------|----------------|
        | [[platform-standup\\|Platform standup]] | work | platform standup |
        | [[board-call]] | svj | board call |

        ## One-Off Meetings

        | Meeting | Space | Date |
        |---------|-------|------|
        | [[offsite]] | work | 2026-11-20 |
        """

    /// The title line mirrors the engine's template (`plugin/phases/core/meeting-prep.md`): "# Name \u{2014} YYYY-MM-DD".
    static func meeting(_ title: String, date: String, time: String?) -> String {
        var text = "# \(title) \u{2014} \(date)\n\n"
        if let time { text += "**Time:** \(time)\n" }
        text += "**Attendees:** Alex, Priya\n\n## Prep\n\n### Suggested Talking Points\n- Release plan\n\n## Notes\n\n- Sam owns the rota\n"
        return text
    }

    /// The standard layout: platform-standup (home, 12-01, 12-08 at 09:30) and priya-1-1 (12-08 at 11:00).
    static func standard() throws -> MeetingsVault {
        let vault = try MeetingsVault()
        try vault.write("# Platform standup\n", to: "knowledge-base/work/meetings/platform-standup/platform-standup.md")
        try vault.write(meeting("Platform standup", date: "2026-12-01", time: "09:30"),
                        to: "knowledge-base/work/meetings/platform-standup/2026-12-01.md")
        try vault.write(meeting("Platform standup", date: "2026-12-08", time: "09:30"),
                        to: "knowledge-base/work/meetings/platform-standup/2026-12-08.md")
        try vault.write(meeting("Priya 1:1", date: "2026-12-08", time: "11:00"),
                        to: "knowledge-base/personal/meetings/priya-1-1/2026-12-08.md")
        return vault
    }

    func write(_ text: String, to path: String) throws {
        let url = root.appendingPathComponent(path)
        try FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
        try Data(text.utf8).write(to: url)
    }

    func load(today: String = "2026-12-08") -> MeetingsCatalog {
        MeetingsCatalog.scan(scoutDirectory: root, today: today) ?? .empty
    }

    func resolve(_ target: String) -> String? {
        MeetingsCatalog.resolve(target, scoutDirectory: root)
    }

    func makeDirectory(_ path: String) throws {
        try FileManager.default.createDirectory(at: root.appendingPathComponent(path), withIntermediateDirectories: true)
    }

    func link(_ path: String, to destination: URL) throws {
        let url = root.appendingPathComponent(path)
        try FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
        try FileManager.default.createSymbolicLink(at: url, withDestinationURL: destination)
    }
}

@Suite("Meetings catalog")
struct MeetingsCatalogTests {
    @Test func namesComeFromTheRegistry() throws {
        let catalog = try MeetingsVault.standard().load()
        let first = try #require(catalog.series.first)
        #expect(first.slug == "platform-standup")
        #expect(first.space == "work")
        #expect(first.name == "Platform standup")
        #expect(first.match == "platform standup")
        #expect(first.isRegistered)
    }

    @Test func registryRowsAreReadFromTheRecurringTableOnly() {
        let rows = MeetingsCatalog.registry(MeetingsVault.registry)
        #expect(rows == [
            .init(slug: "platform-standup", name: "Platform standup", space: "work", match: "platform standup"),
            .init(slug: "board-call", name: "board-call", space: "svj", match: "board call"),
        ])
    }

    @Test func aPathQualifiedLinkGivesItsLastComponentAsTheSlug() {
        let text = """
            ## Active Recurring Meetings

            | Meeting | Space |
            |---------|-------|
            | [[work/meetings/platform-sync/platform-sync\\|Platform sync]] | work |
            | Release review | work |
            """
        #expect(MeetingsCatalog.registry(text) == [
            .init(slug: "platform-sync", name: "Platform sync", space: "work", match: nil),
            .init(slug: "release-review", name: "Release review", space: "work", match: nil),
        ])
    }

    @Test func aFolderWithoutARegistryRowIsListed() throws {
        let catalog = try MeetingsVault.standard().load()
        #expect(catalog.series.map(\.slug) == ["platform-standup", "board-call", "priya-1-1"])
        let priya = try #require(catalog.series.last)
        #expect(priya.space == "personal")
        #expect(priya.match == nil)
        #expect(!priya.isRegistered)
        #expect(priya.name == "priya-1-1")
        #expect(catalog.spaces == ["work", "svj", "personal"])
    }

    @Test func aFolderWithoutARowIsNamedByItsHomeFile() throws {
        let vault = try MeetingsVault.standard()
        try vault.write("---\ntype: meeting-series\n---\n# Priya one on one\n", to: "knowledge-base/personal/meetings/priya-1-1/priya-1-1.md")
        let priya = try #require(vault.load().series.first { $0.slug == "priya-1-1" })
        #expect(priya.name == "Priya one on one")
    }

    @Test func aRegistryRowWithoutAFolderHasNoMeetings() throws {
        let catalog = try MeetingsVault.standard().load()
        let board = try #require(catalog.series.first { $0.slug == "board-call" })
        #expect(board.space == "svj")
        #expect(board.meetings == [])
    }

    @Test func aRowFiledUnderAnotherSpaceStillFindsItsFolder() throws {
        let vault = try MeetingsVault.standard()
        try vault.write("# Board call\n", to: "knowledge-base/personal/meetings/board-call/board-call.md")
        try vault.write(MeetingsVault.meeting("Board call", date: "2026-12-02", time: nil),
                        to: "knowledge-base/personal/meetings/board-call/2026-12-02.md")
        let catalog = vault.load()
        #expect(catalog.series.map(\.slug) == ["platform-standup", "board-call", "priya-1-1"])
        let board = try #require(catalog.series.first { $0.slug == "board-call" })
        #expect(board.space == "personal")
        #expect(board.meetings.map(\.date) == ["2026-12-02"])
    }

    @Test func theHomeFileIsNotAMeeting() throws {
        let vault = try MeetingsVault.standard()
        try vault.write("stray\n", to: "knowledge-base/work/meetings/platform-standup/notes.md")
        let standup = try #require(vault.load().series.first)
        #expect(standup.meetings.map(\.path) == [
            "knowledge-base/work/meetings/platform-standup/2026-12-08.md",
            "knowledge-base/work/meetings/platform-standup/2026-12-01.md",
        ])
        #expect(standup.meetings.allSatisfy { $0.space == "work" && $0.slug == "platform-standup" })
    }

    @Test func meetingsAreNewestFirst() throws {
        let standup = try #require(try MeetingsVault.standard().load().series.first)
        #expect(standup.meetings.map(\.date) == ["2026-12-08", "2026-12-01"])
    }

    @Test func todayIsTheFilesNamedToday() throws {
        let catalog = try MeetingsVault.standard().load(today: "2026-12-08")
        #expect(catalog.today.map(\.path) == [
            "knowledge-base/work/meetings/platform-standup/2026-12-08.md",
            "knowledge-base/personal/meetings/priya-1-1/2026-12-08.md",
        ])
        let first = try #require(catalog.today.first?.summary)
        #expect(first.time == "09:30")
        #expect(first.title == "Platform standup")
        #expect(first.noteCount == 1)
        #expect(first.hasSynthesis == false)
    }

    @Test func aMeetingWithoutATimeIsLastToday() throws {
        let vault = try MeetingsVault.standard()
        try vault.write(MeetingsVault.meeting("Alex sync", date: "2026-12-08", time: nil),
                        to: "knowledge-base/work/meetings/alex-sync/2026-12-08.md")
        try vault.write(MeetingsVault.meeting("Early sync", date: "2026-12-08", time: "8:15"),
                        to: "knowledge-base/work/meetings/early-sync/2026-12-08.md")
        #expect(vault.load().today.map(\.slug) == ["early-sync", "platform-standup", "priya-1-1", "alex-sync"])
    }

    @Test func onlyTheNewestAreRead() throws {
        let vault = try MeetingsVault()
        for day in 1...12 {
            let date = String(format: "2026-11-%02d", day)
            try vault.write(MeetingsVault.meeting("Platform standup", date: date, time: "09:30"),
                            to: "knowledge-base/work/meetings/platform-standup/\(date).md")
        }
        let standup = try #require(vault.load().series.first)
        #expect(standup.meetings.count == 12)
        #expect(standup.meetings.prefix(10).allSatisfy { $0.summary != nil })
        #expect(standup.meetings.suffix(2).allSatisfy { $0.summary == nil })
        #expect(standup.meetings.first?.date == "2026-11-12")
    }

    @Test func resolvesAPrepLink() throws {
        let vault = try MeetingsVault.standard()
        let expected = "knowledge-base/personal/meetings/priya-1-1/2026-12-08.md"
        #expect(MeetingsCatalog.resolve("priya-1-1/2026-12-08", scoutDirectory: vault.root) == expected)
        #expect(MeetingsCatalog.resolve("priya-1-1/2026-12-08.md", scoutDirectory: vault.root) == expected)
        #expect(MeetingsCatalog.resolve(expected, scoutDirectory: vault.root) == expected)
    }

    @Test func anUnknownLinkResolvesToNil() throws {
        let vault = try MeetingsVault.standard()
        #expect(MeetingsCatalog.resolve("nobody/2026-12-08", scoutDirectory: vault.root) == nil)
        #expect(MeetingsCatalog.resolve("platform-standup/2026-11-01", scoutDirectory: vault.root) == nil)
    }

    @Test func aVaultWithoutMeetingsIsEmpty() throws {
        let vault = try MeetingsVault(registry: nil)
        #expect(vault.load() == .empty)
    }

    @Test func lastMeetingIsTheFileBefore() throws {
        let vault = try MeetingsVault.standard()
        let dir = "knowledge-base/work/meetings/platform-standup/"
        #expect(MeetingsCatalog.lastMeeting(before: dir + "2026-12-08.md", scoutDirectory: vault.root) == "2026-12-01")
        #expect(MeetingsCatalog.lastMeeting(before: dir + "2026-12-01.md", scoutDirectory: vault.root) == nil)
    }

    @Test func spaceLabels() {
        #expect(MeetingsCatalog.spaceLabel("work") == "Work")
        #expect(MeetingsCatalog.spaceLabel("personal") == "Personal")
        #expect(MeetingsCatalog.spaceLabel("svj") == "Svj")
    }

    // MARK: - Fix round 1

    @Test func aRegisteredRowWithoutACalendarMatchIsStillRegistered() throws {
        let vault = try MeetingsVault(registry: """
            ## Active Recurring Meetings

            | Meeting | Space |
            |---------|-------|
            | [[platform-standup\\|Platform standup]] | work |
            """)
        try vault.write(MeetingsVault.meeting("Platform standup", date: "2026-12-08", time: "09:30"),
                        to: "knowledge-base/work/meetings/platform-standup/2026-12-08.md")
        let standup = try #require(vault.load().series.first)
        #expect(standup.isRegistered)
        #expect(standup.match == nil)
    }

    @Test func duplicateRegistryRowsGiveOneSeries() throws {
        let vault = try MeetingsVault(registry: nil)
        try vault.write("""
            ## Active Recurring Meetings

            | Meeting | Space | Calendar match |
            |---------|-------|----------------|
            | [[platform-standup\\|Platform standup]] | work | platform standup |
            | [[platform-standup\\|Standup again]] | work | standup |
            """, to: "knowledge-base/meetings.md")
        try vault.write(MeetingsVault.meeting("Platform standup", date: "2026-12-08", time: "09:30"),
                        to: "knowledge-base/work/meetings/platform-standup/2026-12-08.md")
        let catalog = vault.load()
        #expect(catalog.series.map(\.id) == ["work/platform-standup"])
        #expect(catalog.series.first?.name == "Platform standup")
    }

    @Test func aRowWithoutASpaceUsesTheDefaultSpace() {
        let rows = MeetingsCatalog.registry("""
            ## Active Recurring Meetings

            | Meeting | Space | Calendar match |
            |---------|-------|----------------|
            | [[platform-standup]] |  | standup |
            """)
        #expect(rows.map(\.space) == [VaultLayout.defaultSpace])
    }

    @Test func onlyRealDatedFilesAreMeetings() throws {
        let vault = try MeetingsVault.standard()
        let dir = "knowledge-base/work/meetings/platform-standup/"
        try vault.makeDirectory(dir + "2026-12-05.md")
        try vault.write("bad\n", to: dir + "2026-99-99.md")
        try vault.write("bad\n", to: dir + "2026-02-30.md")
        let standup = try #require(vault.load().series.first)
        #expect(standup.meetings.map(\.date) == ["2026-12-08", "2026-12-01"])
    }

    @Test func symlinksAreNeverFollowed() throws {
        let vault = try MeetingsVault.standard()
        let outside = try MeetingsVault(registry: nil)
        try outside.write(MeetingsVault.meeting("Outside", date: "2026-12-08", time: "10:00"), to: "series/2026-12-08.md")
        try vault.link("knowledge-base/work/meetings/outside-series", to: outside.root.appendingPathComponent("series"))
        try vault.link("knowledge-base/work/meetings/platform-standup/2026-12-03.md",
                       to: outside.root.appendingPathComponent("series/2026-12-08.md"))
        let catalog = vault.load()
        #expect(!catalog.series.contains { $0.slug == "outside-series" })
        #expect(catalog.series.first?.meetings.map(\.date) == ["2026-12-08", "2026-12-01"])
        #expect(vault.resolve("outside-series/2026-12-08") == nil)
        #expect(vault.resolve("knowledge-base/work/meetings/outside-series/2026-12-08.md") == nil)
        #expect(vault.resolve("platform-standup/2026-12-03") == nil)
    }

    @Test func resolveTakesOnlyTheDatedFileShape() throws {
        let vault = try MeetingsVault.standard()
        try vault.write("# Priya\n", to: "knowledge-base/people/x.md")
        try vault.write("stray\n", to: "knowledge-base/work/meetings/platform-standup/notes.md")
        let absolute = vault.root.appendingPathComponent("knowledge-base/personal/meetings/priya-1-1/2026-12-08.md").path
        #expect(vault.resolve(absolute) == nil)
        #expect(vault.resolve("../priya-1-1/2026-12-08") == nil)
        #expect(vault.resolve("knowledge-base/work/meetings/../../personal/meetings/priya-1-1/2026-12-08.md") == nil)
        #expect(vault.resolve("file:///knowledge-base/personal/meetings/priya-1-1/2026-12-08.md") == nil)
        #expect(vault.resolve("obsidian://open?file=priya-1-1/2026-12-08") == nil)
        #expect(vault.resolve("platform-standup/notes") == nil)
        #expect(vault.resolve("platform-standup/platform-standup") == nil)
        #expect(vault.resolve("knowledge-base/people/x.md") == nil)
    }

    @Test func resolveStripsAnAliasAndAHeading() throws {
        let vault = try MeetingsVault.standard()
        let expected = "knowledge-base/personal/meetings/priya-1-1/2026-12-08.md"
        #expect(vault.resolve("priya-1-1/2026-12-08|Prep") == expected)
        #expect(vault.resolve("priya-1-1/2026-12-08#Prep") == expected)
        #expect(vault.resolve("priya-1-1/2026-12-08.md#Prep|Prep") == expected)
    }

    @Test func resolveGivesTheNamesAsOnDisk() throws {
        let vault = try MeetingsVault.standard()
        let expected = "knowledge-base/personal/meetings/priya-1-1/2026-12-08.md"
        #expect(vault.resolve("Priya-1-1/2026-12-08") == expected)
        #expect(vault.resolve("knowledge-base/Personal/meetings/PRIYA-1-1/2026-12-08.MD") == expected)
    }

    @Test func aSlugInTwoSpacesResolvesToTheAlphabeticallyFirstSpace() throws {
        let vault = try MeetingsVault.standard()
        try vault.write(MeetingsVault.meeting("Priya 1:1", date: "2026-12-08", time: "11:00"),
                        to: "knowledge-base/work/meetings/priya-1-1/2026-12-08.md")
        #expect(vault.resolve("priya-1-1/2026-12-08") == "knowledge-base/personal/meetings/priya-1-1/2026-12-08.md")
    }

    @Test func lastMeetingRejectsAPathOutsideTheShape() throws {
        let vault = try MeetingsVault.standard()
        #expect(MeetingsCatalog.lastMeeting(before: "../outside/2026-12-08.md", scoutDirectory: vault.root) == nil)
        #expect(MeetingsCatalog.lastMeeting(before: "knowledge-base/people/2026-12-08.md", scoutDirectory: vault.root) == nil)
        #expect(MeetingsCatalog.lastMeeting(
            before: "knowledge-base/work/meetings/platform-standup/../platform-standup/2026-12-08.md",
            scoutDirectory: vault.root
        ) == nil)
    }

    @Test func twelveHourAndInvalidTimesSort() throws {
        let vault = try MeetingsVault()
        let times: [(String, String?)] = [
            ("pm-call", "2:30 PM"), ("am-call", "9:30 AM"), ("midnight", "24:00"), ("nonsense", "99:99"),
            ("lunch", "13:00"), ("untimed", nil), ("noon", "12:00 PM"),
        ]
        for (slug, time) in times {
            try vault.write(MeetingsVault.meeting(slug, date: "2026-12-08", time: time),
                            to: "knowledge-base/work/meetings/\(slug)/2026-12-08.md")
        }
        #expect(vault.load().today.map(\.slug) == ["am-call", "noon", "lunch", "pm-call", "midnight", "nonsense", "untimed"])
    }

    // MARK: - Fix round 2

    @Test func resolvesAKnowledgeBaseRelativePath() throws {
        let vault = try MeetingsVault.standard()
        let expected = "knowledge-base/personal/meetings/priya-1-1/2026-12-08.md"
        #expect(vault.resolve("personal/meetings/priya-1-1/2026-12-08") == expected)
        #expect(vault.resolve("Personal/Meetings/Priya-1-1/2026-12-08.md|Prep") == expected)
        #expect(vault.resolve("work/meetings/priya-1-1/2026-12-08") == nil)
    }

    @Test func aFourPartPathOutsideAMeetingsFolderIsNil() throws {
        let vault = try MeetingsVault.standard()
        try vault.write("x\n", to: "knowledge-base/work/projects/x/2026-12-08.md")
        try vault.write("x\n", to: "knowledge-base/svj/notes/board-call/2026-12-08.md")
        #expect(vault.resolve("work/projects/x/2026-12-08") == nil)
        #expect(vault.resolve("svj/meetings/board-call/2026-12-08") == nil)
        #expect(vault.resolve("knowledge-base/svj/meetings/board-call/2026-12-08.md") == nil)
    }

    @Test func aTimeWithSecondsIsReadAsItsMinutes() throws {
        let vault = try MeetingsVault()
        for (slug, time) in [("late", "10:00"), ("early", "9:30:00"), ("middle", "09:45:30 AM")] {
            try vault.write(MeetingsVault.meeting(slug, date: "2026-12-08", time: time),
                            to: "knowledge-base/work/meetings/\(slug)/2026-12-08.md")
        }
        #expect(vault.load().today.map(\.slug) == ["early", "middle", "late"])
    }

    @Test func theAsyncLoadReadsTheCatalog() async throws {
        let vault = try MeetingsVault.standard()
        let catalog = await MeetingsCatalog.load(scoutDirectory: vault.root, today: "2026-12-08")
        #expect(catalog == vault.load())
        #expect(catalog?.series.isEmpty == false)
    }

    @Test func aCancelledLoadGivesNil() async throws {
        let vault = try MeetingsVault.standard()
        let root = vault.root
        let task = Task { await MeetingsCatalog.load(scoutDirectory: root, today: "2026-12-08") }
        task.cancel()
        let result = await task.value
        #expect(result == nil)
        _ = vault
    }
}
