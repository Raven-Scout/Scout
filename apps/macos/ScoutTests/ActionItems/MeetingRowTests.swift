import Testing
import Foundation
@testable import Scout

/// The Meetings table of the daily action-items file as typed rows.
@Suite("Meeting rows")
struct MeetingRowTests {
    private static func table(_ rows: [[String]], headers: [String] = ["Time", "Meeting", "Prep", "Status"]) -> ActionSection.Table {
        .init(headers: headers, rows: rows)
    }

    /// Through the real parser: the Prep cell must still hold its wikilink.
    @Test func parserKeepsTheWikilinkInThePrepCell() throws {
        let text = """
        # Action Items — Wednesday, December 9, 2026

        ## 📅 Meetings

        | Time | Meeting | Prep | Status |
        |------|---------|------|--------|
        | 09:30 | Platform standup | [[platform-standup/2026-12-08|prep]] | upcoming |
        """
        let doc = try ActionItemsParser.parse(
            text: text,
            sourceURL: URL(fileURLWithPath: "/tmp/action-items-2026-12-09.md"),
            sourceBytes: text.utf8.count
        )
        let meetings = try #require(doc.sections.first { $0.kind == .meetings })
        let table = try #require(meetings.tables.first)
        #expect(table.rows.first?[2] == "[[platform-standup/2026-12-08|prep]]")
        let rows = try #require(MeetingRow.rows(from: table))
        #expect(rows.first?.prepNote == "platform-standup/2026-12-08")
    }

    @Test func parsesTheContractTable() throws {
        let rows = try #require(MeetingRow.rows(from: Self.table([
            ["09:30", "Platform standup", "[[platform-standup/2026-12-08|prep]]", "upcoming"],
        ])))
        #expect(rows.count == 1)
        #expect(rows[0].time == "09:30")
        #expect(rows[0].name == "Platform standup")
        #expect(rows[0].prepNote == "platform-standup/2026-12-08")
        #expect(rows[0].status == "upcoming")
    }

    @Test func emptyPrepCellMeansNoPrepNote() throws {
        let rows = try #require(MeetingRow.rows(from: Self.table([
            ["10:00", "Design sync", "", "upcoming"],
            ["11:00", "1:1 with Priya", "—", "done"],
        ])))
        #expect(rows.map(\.prepNote) == [nil, nil])
    }

    @Test func headersMatchWhateverTheirCase() {
        let table = Self.table([["09:30", "Standup", "", "upcoming"]], headers: ["TIME", "meeting", "Prep", "sTaTuS"])
        #expect(MeetingRow.rows(from: table)?.count == 1)
    }

    @Test func anotherTableShapeIsNotMeetings() {
        let table = Self.table([["09:30", "Standup"]], headers: ["Time", "Meeting"])
        #expect(MeetingRow.rows(from: table) == nil)
    }

    @Test func shortRowIsSkippedNotCrashed() throws {
        let rows = try #require(MeetingRow.rows(from: Self.table([
            ["09:30", "Standup"],
            ["10:00", "Design sync", "", "upcoming"],
        ])))
        #expect(rows.map(\.name) == ["Design sync"])
    }

    // MARK: - splitTableCells

    static let sharedRows: [(String, [String])] = [
        (" 09:30 | Platform standup | [[platform-standup/2026-12-08\\|prep]] | upcoming ",
         ["09:30", "Platform standup", "[[platform-standup/2026-12-08|prep]]", "upcoming"]),
        (" [[a|b]] | [[c/d|e]] | upcoming ", ["[[a|b]]", "[[c/d|e]]", "upcoming"]),
        (" a \\| b | c ", ["a | b", "c"]),
        (" 09:30 | Standup [[plat | upcoming ", ["09:30", "Standup [[plat", "upcoming"]),
        (" [[work/meetings/board-call/board-call\\|Board call]] | svj | board call ",
         ["[[work/meetings/board-call/board-call|Board call]]", "svj", "board call"]),
        (" 09:30 |  | done ", ["09:30", "", "done"]),
    ]

    @Test(arguments: Self.sharedRows) func sharedTableRows(_ row: (String, [String])) {
        #expect(splitTableCells(row.0).map { $0.trimmingCharacters(in: .whitespaces) } == row.1)
    }

    @Test func anEscapedPrepLinkResolves() throws {
        let text = """
        # Action Items

        ## 📅 Meetings

        | Time | Meeting | Prep | Status |
        |------|---------|------|--------|
        | 09:30 | Platform standup | [[platform-standup/2026-12-08\\|prep]] | upcoming |
        """
        let doc = try ActionItemsParser.parse(
            text: text,
            sourceURL: URL(fileURLWithPath: "/tmp/action-items-2026-12-09.md"),
            sourceBytes: text.utf8.count
        )
        let meetings = try #require(doc.sections.first { $0.kind == .meetings })
        let table = try #require(meetings.tables.first)
        #expect(table.rows.count == 1)
        let cells = try #require(table.rows.first)
        #expect(cells.count == 4)
        #expect(cells[2] == "[[platform-standup/2026-12-08|prep]]")
        #expect(MeetingRow.rows(from: table)?.first?.prepNote == "platform-standup/2026-12-08")
    }

    @Test func unclosedLinkOpenerSplitsOnEveryPipe() {
        #expect(splitTableCells(" 09:30 | Standup [[plat | upcoming ")
            == [" 09:30 ", " Standup [[plat ", " upcoming "])
    }

    @Test func unaliasedLinkIsOneCell() {
        #expect(splitTableCells(" 09:30 | Standup | [[note]] | upcoming ").count == 4)
    }

    @Test func aliasedLinksInTwoCellsOfOneRow() {
        let cells = splitTableCells(" [[a|b]] | [[c/d|e]] | upcoming ")
        #expect(cells == [" [[a|b]] ", " [[c/d|e]] ", " upcoming "])
    }

    @Test func anEscapedPipeIsAPipe() {
        #expect(splitTableCells("a \\| b | c") == ["a | b ", " c"])
    }
}
