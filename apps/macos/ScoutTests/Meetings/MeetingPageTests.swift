import Foundation
import Testing
@testable import Scout

/// What the meeting page shows of a meeting file, worked out without drawing it.
@MainActor
@Suite("Meeting page")
struct MeetingPageTests {
    private let file = MeetingFile(text: MeetingFileTests.template)
    private let ref = MeetingRef(target: "knowledge-base/work/meetings/platform-standup/2026-12-08.md",
                                 name: "platform-standup", time: "10:00", status: "upcoming", isResolved: true)
    private let dayLabel: (String) -> String = { _ in "Mon 7 Dec" }

    private func pairs(_ facts: [ActionItemPage.Fact]) -> [String] { facts.map { "\($0.label)=\($0.value)" } }

    @Test func factsListWhatTheFileHas() {
        let facts = MeetingPage.facts(file: file, ref: ref, status: "upcoming", space: "work",
                                      lastMeeting: "2026-12-01", dayLabel: dayLabel)
        #expect(pairs(facts) == ["Time=09:30", "Attendees=Alex, Priya", "Space=Work", "Last meeting=Mon 7 Dec",
                                 "Status=upcoming"])
    }

    @Test func factsWithoutStatusOrHistory() {
        let facts = MeetingPage.facts(file: file, ref: ref, status: nil, space: "work", lastMeeting: nil,
                                      dayLabel: dayLabel)
        #expect(pairs(facts) == ["Time=09:30", "Attendees=Alex, Priya", "Space=Work"])
    }

    @Test func aFileWithoutTimeTakesTheRefsTime() {
        let bare = MeetingFile(text: "# Kickoff\n\n## Agenda\n- Scope\n")
        let facts = MeetingPage.facts(file: bare, ref: ref, status: nil, space: nil, lastMeeting: nil,
                                      dayLabel: dayLabel)
        #expect(pairs(facts) == ["Time=10:00"])
    }

    @Test func headerTagsToday() {
        #expect(MeetingPage.headerTags(file: file, ref: ref, status: "upcoming", today: "2026-12-08",
                                       dayLabel: dayLabel) == ["Today 09:30", "upcoming"])
    }

    @Test func headerTagsOnAnEarlierDay() {
        #expect(MeetingPage.headerTags(file: file, ref: ref, status: nil, today: "2026-12-11",
                                       dayLabel: dayLabel) == ["Mon 7 Dec 09:30"])
    }

    @Test func headerTagsWithoutADayOrATime() {
        let undated = MeetingRef(target: "notes/kickoff", name: "Kickoff", time: nil, status: nil)
        let bare = MeetingFile(text: "# Kickoff\n")
        #expect(MeetingPage.headerTags(file: bare, ref: undated, status: nil, today: "2026-12-11",
                                       dayLabel: dayLabel).isEmpty)
    }

    @Test func theTitleComesFromTheFile() {
        #expect(MeetingPage.title(file: file, ref: ref) == "Platform standup")
        #expect(MeetingPage.title(file: MeetingFile(text: "Just notes.\n"), ref: ref) == "platform-standup")
    }

    @Test func theMissingLineNamesTheLink() {
        let missing = MeetingRef(target: "platform-standup/2026-12-08", name: "Platform standup", time: nil,
                                 status: nil)
        #expect(MeetingPage.missingLine(missing) == "No meeting file matches platform-standup/2026-12-08.")
    }

    @Test func theSpaceIsTheFoldersUnderTheKnowledgeBase() {
        #expect(MeetingPage.space(of: "knowledge-base/work/meetings/platform-standup/2026-12-08.md") == "work")
        #expect(MeetingPage.space(of: "platform-standup/2026-12-08") == nil)
    }

    /// The Status is the day's rail row whose Prep link opens this file, by the resolved path, not the link's
    /// text; the ref's only when no row is found.
    @Test func theStatusComesFromTheRowThatLinksTheFile() {
        let path = "knowledge-base/work/meetings/platform-standup/2026-12-08.md"
        let rows = [
            MeetingRow(id: 0, time: "09:00", name: "Other", prepNote: "other/2026-12-08", status: "done"),
            MeetingRow(id: 1, time: "09:30", name: "Standup", prepNote: "Platform-Standup/2026-12-08|prep",
                       status: "in progress"),
        ]
        let resolve: (String) -> String? = { $0.lowercased().hasPrefix("platform-standup") ? path : nil }
        #expect(MeetingPage.rowStatus(rows: rows, path: path, resolve: resolve) == "in progress")
        #expect(MeetingPage.rowStatus(rows: rows, path: path.uppercased(), resolve: resolve) == "in progress")
        #expect(MeetingPage.rowStatus(rows: Array(rows.prefix(1)), path: path, resolve: resolve) == nil)
        #expect(MeetingPage.status(row: nil, ref: ref) == "upcoming")
        #expect(MeetingPage.status(row: "done", ref: ref) == "done")
        // An empty Status cell says nothing: the ref's stands.
        #expect(MeetingPage.status(row: " ", ref: ref) == "upcoming")
    }

    @Test func statusLines() {
        #expect(MeetingPage.statusLine(.pending, editedHere: true) == "Saving\u{2026}")
        #expect(MeetingPage.statusLine(.pending, editedHere: false) == "Saving\u{2026}")
        #expect(MeetingPage.statusLine(.saving, editedHere: true) == "Saving\u{2026}")
        #expect(MeetingPage.statusLine(.saved, editedHere: true) == "Saved just now")
        #expect(MeetingPage.statusLine(.saved, editedHere: false) == "")
        #expect(MeetingPage.statusLine(.changedOnDisk, editedHere: false) == "Changed on disk")
        #expect(MeetingPage.statusLine(.failed("x"), editedHere: true) == "x")
        #expect(MeetingPage.statusLine(.loading, editedHere: false) == "")
    }

    @Test func notesLineInvitesWhenEmpty() {
        #expect(MeetingPage.notesLine(.saved, notesEmpty: true, editedHere: false)
                == "Saved as you type. No button needed.")
        #expect(MeetingPage.notesLine(.saved, notesEmpty: true, editedHere: true)
                == "Saved as you type. No button needed.")
        #expect(MeetingPage.notesLine(.pending, notesEmpty: false, editedHere: true) == "Saving\u{2026}")
        #expect(MeetingPage.notesLine(.saved, notesEmpty: false, editedHere: true) == "Saved just now")
        // Notes already there, not edited on this page: "Saved", as the prototype's `#nstat` starts.
        #expect(MeetingPage.notesLine(.saved, notesEmpty: false, editedHere: false) == "Saved")
        #expect(MeetingPage.notesLine(.failed("x"), notesEmpty: false, editedHere: true) == "x")
    }

    /// Saving is paused while the file changed on disk: the caption under the Notes says so, notes or none.
    @Test func notesLineSaysSavingIsPaused() {
        #expect(MeetingPage.notesLine(.changedOnDisk, notesEmpty: false, editedHere: true)
                == "Not saving: the file changed on disk")
        #expect(MeetingPage.notesLine(.changedOnDisk, notesEmpty: true, editedHere: false)
                == "Not saving: the file changed on disk")
    }

    /// Values from the file's header lines are shown as text: links by their text, no backticks, no index link
    /// in front.
    @Test func factTextReadsLikeText() {
        #expect(MeetingPage.factText("[[people]] Alex Example (accepted), Priya Example (`needsAction`)")
                == "Alex Example (accepted), Priya Example (needsAction)")
        #expect(MeetingPage.factText("[[people/alex|Alex]], [[people/priya]] and Sam") == "Alex, priya and Sam")
        #expect(MeetingPage.factText("[[Alex Example]] (accepted)") == "Alex Example (accepted)")
        // Only the generic link: nothing to show, so the row is left out.
        #expect(MeetingPage.factText("[[people]]") == "")
        #expect(MeetingPage.factText(" [[Attendees]] ") == "")
        #expect(MeetingPage.factText("[[people]]Alex") == "Alex")
        #expect(MeetingPage.factText("[[people|People]] Alex") == "Alex")
        // A person's own link in slug form is a name, not an index.
        #expect(MeetingPage.factText("[[alex-work]] (accepted), [[sam-work]]") == "alex-work (accepted), sam-work")
        #expect(MeetingPage.factText("[[sam]] (`needsAction`)") == "sam (needsAction)")
        #expect(MeetingPage.factText("[[people/sam.md#Role|]] joins") == "sam joins")
        #expect(MeetingPage.factText("`09:30`-`10:00` CET") == "09:30-10:00 CET")
        #expect(MeetingPage.factText("Alex, Priya") == "Alex, Priya")
    }

    @Test func theDetailsShowCleanedValues() {
        let file = MeetingFile(text: "# Standup\n\n**Time:** `09:30`\n**Attendees:** [[people]] Alex (`accepted`)\n")
        let ref = MeetingRef(target: "standup/2026-12-08", name: "Standup", time: nil, status: nil)
        let facts = MeetingPage.facts(file: file, ref: ref, status: nil, space: nil, lastMeeting: nil,
                                      dayLabel: { $0 })
        #expect(facts.map(\.value) == ["09:30", "Alex (accepted)"])
        let bare = MeetingFile(text: "# Standup\n\n**Time:** `09:30`\n**Attendees:** [[people]]\n")
        #expect(MeetingPage.facts(file: bare, ref: ref, status: nil, space: nil, lastMeeting: nil,
                                  dayLabel: { $0 }).map(\.label) == ["Time"])
    }

    /// Today's list dims a meeting that is over: its file has a Synthesis.
    @Test func aMeetingWithASynthesisIsPast() {
        func meeting(_ text: String) -> MeetingsCatalog.Meeting {
            MeetingsCatalog.Meeting(path: "knowledge-base/work/meetings/standup/2026-12-08.md", space: "work",
                                    slug: "standup", date: "2026-12-08",
                                    summary: .init(MeetingFile(text: text)))
        }
        #expect(MeetingsView.isPast(meeting("# Standup\n\n## Synthesis\n\n- Decided\n")))
        #expect(!MeetingsView.isPast(meeting("# Standup\n\n## Synthesis\n\n")))
        #expect(!MeetingsView.isPast(MeetingsCatalog.Meeting(path: "x", space: "work", slug: "s", date: "d",
                                                             summary: nil)))
    }

    /// The rail dims a row the run marked done.
    @Test func aRailRowMarkedDoneIsPast() {
        typealias Row = BriefingRail.MeetingRailRow
        #expect(Row.isPast(status: "done"))
        #expect(Row.isPast(status: " Done "))
        #expect(!Row.isPast(status: "upcoming"))
        #expect(!Row.isPast(status: ""))
    }
}
