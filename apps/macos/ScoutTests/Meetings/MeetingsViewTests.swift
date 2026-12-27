import Foundation
import Testing
@testable import Scout

/// What the Meetings page shows of the catalog, worked out without drawing it: a row's tags, the counts, how
/// many meetings a series shows, the space filter and the route a row opens.
@MainActor
@Suite("Meetings page")
struct MeetingsViewTests {
    private static let today = "2026-12-08"

    /// A meeting file's summary: `synthesis` writes a Synthesis, `notes` that many note lines.
    private func summary(synthesis: Bool = false, notes: Int = 0, time: String? = "09:30") -> MeetingsCatalog.Summary {
        var text = "# Platform standup\n\n"
        if let time { text += "**Time:** \(time)\n" }
        text += "\n## Prep\n\n### Suggested Talking Points\n- Release plan\n\n## Notes\n\n"
        text += (0..<notes).map { "- Note \($0 + 1) from Sam\n" }.joined()
        if synthesis { text += "\n## Synthesis\n\nShip on Friday.\n" }
        return MeetingsCatalog.Summary(MeetingFile(text: text))
    }

    private func meeting(_ date: String, space: String = "work", slug: String = "platform-standup",
                         summary: MeetingsCatalog.Summary?) -> MeetingsCatalog.Meeting {
        MeetingsCatalog.Meeting(path: "knowledge-base/\(space)/meetings/\(slug)/\(date).md", space: space,
                                slug: slug, date: date, summary: summary)
    }

    private func series(_ slug: String, space: String, name: String, meetings: [MeetingsCatalog.Meeting])
        -> MeetingsCatalog.Series {
        MeetingsCatalog.Series(slug: slug, space: space, name: name, match: nil, isRegistered: false,
                               meetings: meetings)
    }

    @Test func todayIsPrepReady() {
        let today = meeting(Self.today, summary: summary())
        #expect(MeetingsView.rowTags(today, today: Self.today) == ["prep ready"])
        // A meeting today that already has its synthesis says so.
        let done = meeting(Self.today, summary: summary(synthesis: true))
        #expect(MeetingsView.rowTags(done, today: Self.today) == ["synthesis written"])
    }

    @Test func anEarlierMeetingSaysWhetherItHasASynthesis() {
        let written = meeting("2026-12-01", summary: summary(synthesis: true, notes: 2))
        #expect(MeetingsView.rowTags(written, today: Self.today) == ["synthesis written", "2 notes"])
        let bare = meeting("2026-12-01", summary: summary())
        #expect(MeetingsView.rowTags(bare, today: Self.today) == ["no synthesis"])
    }

    @Test func oneNoteIsSingular() {
        let one = meeting("2026-12-01", summary: summary(notes: 1))
        #expect(MeetingsView.rowTags(one, today: Self.today) == ["no synthesis", "1 note"])
    }

    @Test func noSummaryNoTags() {
        #expect(MeetingsView.rowTags(meeting("2026-12-01", summary: nil), today: Self.today).isEmpty)
    }

    @Test func countLabels() {
        #expect(MeetingsView.countLabel(0) == "0 meetings")
        #expect(MeetingsView.countLabel(1) == "1 meeting")
        #expect(MeetingsView.countLabel(3) == "3 meetings")
    }

    @Test func aSeriesShowsTenUntilAsked() {
        let dates = (1...12).map { String(format: "2026-11-%02d", 30 - $0) }
        let many = series("platform-standup", space: "work", name: "Platform standup",
                          meetings: dates.map { meeting($0, summary: nil) })
        #expect(MeetingsView.shown(many, showAll: false).count == 10)
        #expect(MeetingsView.shown(many, showAll: false).first?.date == dates.first)
        #expect(MeetingsView.shown(many, showAll: true).count == 12)
    }

    @Test func aSpaceFiltersTodayAndSeries() {
        let standupToday = meeting(Self.today, summary: summary())
        let priyaToday = meeting(Self.today, space: "personal", slug: "priya-1-1", summary: summary(time: "11:00"))
        let catalog = MeetingsCatalog(
            series: [series("platform-standup", space: "work", name: "Platform standup", meetings: [standupToday]),
                     series("board-call", space: "svj", name: "board-call", meetings: []),
                     series("priya-1-1", space: "personal", name: "Priya 1:1", meetings: [priyaToday])],
            today: [standupToday, priyaToday], spaces: ["work", "svj", "personal"])
        let personal = MeetingsView.filtered(catalog, space: "personal")
        #expect(personal.today.map(\.slug) == ["priya-1-1"])
        #expect(personal.series.map(\.slug) == ["priya-1-1"])
        let all = MeetingsView.filtered(catalog, space: nil)
        #expect(all.today.count == 2)
        #expect(all.series.count == 3)
    }

    @Test func aRowOpensItsFile() {
        let past = meeting("2026-12-01", summary: summary(time: "09:30"))
        let standup = series("platform-standup", space: "work", name: "Platform standup", meetings: [past])
        let ref = MeetingsView.ref(past, series: standup)
        #expect(ref.target == past.path)
        #expect(ref.name == "Platform standup")
        #expect(ref.time == "09:30")
        #expect(ref.status == nil)
        #expect(ref.date == "2026-12-01")
    }

    /// The space switch's pick survives a reload while the vault has it among two spaces or more; else it is All.
    @Test func aSpaceGoneFromTheVaultFallsBackToAll() {
        #expect(MeetingsView.keptSpace("svj", in: ["work", "svj"]) == "svj")
        #expect(MeetingsView.keptSpace("svj", in: ["work", "personal"]) == nil)
        #expect(MeetingsView.keptSpace("work", in: ["work"]) == nil)
        #expect(MeetingsView.keptSpace(nil, in: ["work", "svj"]) == nil)
    }

    /// VoiceOver says the row's series and its when, as the row shows them.
    @Test func theCursorRowIsAnnouncedWithItsWhen() {
        #expect(MeetingsView.announcement(series: "Platform standup", when: "Tue, Dec 1") == "Platform standup, Tue, Dec 1")
        #expect(MeetingsView.announcement(series: "priya-1-1", when: "Today 11:00") == "priya-1-1, Today 11:00")
    }
}
