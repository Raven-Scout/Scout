import Foundation
import Testing
@testable import Scout

@Suite("Day changes")
struct DayChangesTests {
    private let zone = TimeZone(identifier: "UTC")!

    private func document(_ body: String, stem: String = "2026-12-08") throws -> ActionItemsDocument {
        let text = "# Daily Briefing\n\n" + body
        return try ActionItemsParser.parse(text: text,
            sourceURL: URL(fileURLWithPath: "/tmp/action-items-\(stem).md"), sourceBytes: text.utf8.count)
    }

    private func changes(_ before: String, _ after: String) throws -> [String: DayChange] {
        try DayChanges.compare(today: document(after), previous: document(before, stem: "2026-12-07"))
    }

    @Test func aTagNotInThePreviousFileIsNew() throws {
        #expect(try changes("## 🟡 To Do\n- [ ] [#IOTA] Book the room",
                            "## 🟡 To Do\n- [ ] [#NTX] Send the readout") == ["NTX": .new])
    }

    @Test func aTagParkedInACollapsedGroupIsNotNew() throws {
        let before = "## 🟡 To Do\n<details>\n<summary>Parked</summary>\n\n- [ ] [#IOTA] Book the room\n\n</details>"
        let previous = try document(before)
        #expect(previous.sections.first?.collapsed.first?.tasks.first?.shortPrefix == "IOTA")
        #expect(try changes(before, "## 🟡 To Do\n- [ ] [#IOTA] Book the room").isEmpty)
    }

    @Test func aMoveBetweenSectionsIsAChange() throws {
        #expect(try changes("## 🟡 To Do\n- [ ] [#XI7391] Review the draft",
                            "## 🔴 Urgent\n- [ ] [#XI7391] Review the draft") == ["XI7391": .changed])
    }

    @Test func aReworderIsAChange() throws {
        #expect(try changes("## 🟡 To Do\n- [ ] [#BBBB] **Readout**: draft the readout",
                            "## 🟡 To Do\n- [ ] [#BBBB] **Readout**: send the readout") == ["BBBB": .changed])
    }

    @Test func onlyDatesMovingIsNoChange() throws {
        #expect(try changes("## 🟡 To Do\n- [ ] [#XI7391] **Readout**: due Dec 11, 2 days late; updated 07:30",
                            "## 🟡 To Do\n- [ ] [#XI7391] **Readout**: due Dec 11, 3 days late; updated 13:01").isEmpty)
    }

    @Test func fieldsAndCommentsAreNoChange() throws {
        let row = "## 🟡 To Do\n- [ ] [#XI7391] Review the draft"
        let after = row + "\n  - estimate: 45m (raw: 30m, kind: deep)\n  - State: doing\n  - //==<< Alex: Ready to review >>==//\n  - Extra detail"
        let parsed = try document(after)
        #expect(parsed.sections.first?.tasks.first?.fields.state == .doing)
        #expect(parsed.sections.first?.tasks.first?.plan.estimateMinutes == 45)
        #expect(parsed.sections.first?.tasks.first?.comments.isEmpty == false)
        #expect(try changes(row, after).isEmpty)
    }

    @Test func aReopenedActionItemIsAChange() throws {
        #expect(try changes("## 🟡 To Do\n- [x] [#XI7391] Review the draft",
                            "## 🟡 To Do\n- [ ] [#XI7391] Review the draft") == ["XI7391": .changed])
    }

    @Test func focusCopiesAreNotCompared() throws {
        #expect(try changes("## 🟡 To Do\n- [ ] [#IOTA] Book the room",
                            "## 💡 Today's Focus\n- [ ] [#NTX] Send the readout").isEmpty)
    }

    @Test func noPreviousFileMeansNoBadges() throws {
        #expect(try DayChanges.compare(today: document("## 🟡 To Do\n- [ ] [#NTX] Send the readout"),
                                       previous: nil).isEmpty)
    }

    private func vault() throws -> URL {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: root.appendingPathComponent(VaultLayout.actionItemsArchiveDir),
                                                withIntermediateDirectories: true)
        return root
    }

    @Test func thePreviousFileMaySitInTheArchive() throws {
        let root = try vault()
        defer { try? FileManager.default.removeItem(at: root) }
        let live = root.appendingPathComponent("\(VaultLayout.actionItemsDir)/action-items-2026-12-07.md")
        let archived = root.appendingPathComponent("\(VaultLayout.actionItemsArchiveDir)/action-items-2026-12-05.md")
        for url in [live, archived] { try "# Day".write(to: url, atomically: true, encoding: .utf8) }
        let day = try #require(ActionItemsDay.date(fromStem: "2026-12-08", timeZone: zone))
        #expect(DayChanges.previousFile(before: day, scoutDirectory: root, timeZone: zone)?.lastPathComponent == live.lastPathComponent)
        try FileManager.default.removeItem(at: live)
        #expect(DayChanges.previousFile(before: day, scoutDirectory: root, timeZone: zone)?.deletingLastPathComponent().lastPathComponent == "archive")
        try FileManager.default.removeItem(at: archived)
        #expect(DayChanges.previousFile(before: day, scoutDirectory: root, timeZone: zone) == nil)
    }

    @Test func theDayItselfIsNotPrevious() throws {
        let root = try vault()
        defer { try? FileManager.default.removeItem(at: root) }
        for name in ["action-items-2026-12-08.md", "action-items-2026-12-09.md", "other-2026-12-07.md"] {
            try "# Day".write(to: root.appendingPathComponent(VaultLayout.actionItemsDir)
                .appendingPathComponent(name), atomically: true, encoding: .utf8)
        }
        let day = try #require(ActionItemsDay.date(fromStem: "2026-12-08", timeZone: zone))
        #expect(DayChanges.previousFile(before: day, scoutDirectory: root, timeZone: zone) == nil)
    }

    @Test func foldDatesFoldsTheEnginesForms() {
        let token = DayChanges.foldDates("today")
        #expect(token != "today")
        for text in ["2026-12-08 13:01", "Dec 8", "8th Dec", "Tue", "today", "3 working days", "12/08",
                     "Mon 2026-12-08 13:01", "2pm", "three weeks", "3d", "day 4", "T+2"] {
            #expect(DayChanges.foldDates(text) == token, "Did not fold \(text)")
        }
        for text in ["PR #925", "4,411 CZK", "snoozed-until: 2026-12-08", "may", "sun", "500 h budget"] {
            #expect(DayChanges.foldDates(text) == text)
        }
    }

    @Test func aChangeOnlyComparesTodaysFile() throws {
        // A regular file cannot be listed as a directory. An earlier day exits before any folder read.
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try "not a directory".write(to: root, atomically: true, encoding: .utf8)
        defer { try? FileManager.default.removeItem(at: root) }
        let day = try #require(ActionItemsDay.date(fromStem: "2026-12-08", timeZone: zone))
        let today = try #require(ActionItemsDay.date(fromStem: "2026-12-09", timeZone: zone))
        #expect(try DayChanges.load(today: document("## 🟡 To Do\n- [ ] [#NTX] Send the readout"), day: day,
                                    scoutDirectory: root, timeZone: zone, now: today).isEmpty)
    }

    @Test func onlyOpenTopLevelPriorityRowsAreComparedAndTheFirstTagWins() throws {
        let before = try document("## 🟡 To Do\n- [ ] [#XI7391] Review the draft")
        let today = try document("""
        ## 🟡 To Do
        - [ ] [#XI7391] Review the draft
        - [ ] [#XI7391] A later duplicate
          - [ ] [#NTX] A nested action item
        - [x] [#IOTA] A done action item
        - [ ] Untagged action item
        ## ✅ Recently Completed
        - [ ] [#7391K] A completed section row
        ## 📋 Digest
        - [ ] [#NTX] A digest row
        ## 📅 Meetings
        - [ ] [#IOTA] A meeting row
        ## 🟡 To Do
        <details><summary>Parked</summary>

        - [ ] [#BBBB] A collapsed row

        </details>
        """)
        #expect(DayChanges.compare(today: today, previous: before).isEmpty)
    }

    @Test func previousParseIsReusedUntilItsModificationDateChanges() throws {
        let root = try vault()
        defer { try? FileManager.default.removeItem(at: root) }
        let url = root.appendingPathComponent("\(VaultLayout.actionItemsDir)/action-items-2026-12-07.md")
        let day = try #require(ActionItemsDay.date(fromStem: "2026-12-08", timeZone: zone))
        let today = try document("## 🟡 To Do\n- [ ] [#XI7391] Review the draft")
        let stamp = Date(timeIntervalSince1970: 1_796_688_000)
        try "# Day\n## 🟡 To Do\n- [ ] [#XI7391] Review the draft".write(to: url, atomically: true, encoding: .utf8)
        try FileManager.default.setAttributes([.modificationDate: stamp], ofItemAtPath: url.path)
        var cache = DayChanges.PreviousCache()
        #expect(DayChanges.load(today: today, day: day, scoutDirectory: root, timeZone: zone,
                                now: day, cache: &cache).isEmpty)
        #expect(cache.document?.sections.first?.tasks.first?.subject == "Review the draft")
        // Replacing bytes while preserving the cache key distinguishes reuse from another parse.
        try "# Day\n## 🟡 To Do\n- [ ] [#XI7391] Send the draft".write(to: url, atomically: true, encoding: .utf8)
        try FileManager.default.setAttributes([.modificationDate: stamp], ofItemAtPath: url.path)
        #expect(DayChanges.load(today: today, day: day, scoutDirectory: root, timeZone: zone,
                                now: day, cache: &cache).isEmpty)
        try FileManager.default.setAttributes([.modificationDate: stamp.addingTimeInterval(60)], ofItemAtPath: url.path)
        #expect(DayChanges.load(today: today, day: day, scoutDirectory: root, timeZone: zone,
                                now: day, cache: &cache) == ["XI7391": .changed])
    }

}
