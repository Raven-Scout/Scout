import Testing
import Foundation
@testable import Scout

@Suite("Task context note — loader")
struct TaskContextNoteTests {
    private func vault() throws -> URL {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("ctx-\(UUID().uuidString)")
        try FileManager.default.createDirectory(
            at: dir.appendingPathComponent("action-items/context"), withIntermediateDirectories: true)
        return dir
    }

    private func write(_ text: String, tag: String, in vault: URL) throws {
        try text.write(to: vault.appendingPathComponent("action-items/context/\(tag).md"),
                       atomically: true, encoding: .utf8)
    }

    @Test func urlForValidTag() throws {
        let v = try vault()
        #expect(TaskContextNote.url(for: "DETX", scoutDirectory: v)?.path
                == v.appendingPathComponent("action-items/context/DETX.md").path)
    }

    @Test(arguments: ["../X", "ab", "TOOLONGTAG", "1234", "DE/TX", "DETX.md", ""])
    func badTagsReadNothing(tag: String) throws {
        let v = try vault()
        try write("secret", tag: "DETX", in: v)
        #expect(TaskContextNote.url(for: tag, scoutDirectory: v) == nil)
        #expect(TaskContextNote.load(tag: tag, scoutDirectory: v) == nil)
    }

    @Test func loadStripsFrontmatter() throws {
        let v = try vault()
        try write("---\ntag: DETX\ntitle: \"Order\"\n---\n\nWaiting on Priya.\n", tag: "DETX", in: v)
        #expect(TaskContextNote.load(tag: "DETX", scoutDirectory: v) == "Waiting on Priya.")
    }

    @Test func noFrontmatterKeepsWholeText() throws {
        let v = try vault()
        try write("Just a body.\n", tag: "PLN", in: v)
        #expect(TaskContextNote.load(tag: "PLN", scoutDirectory: v) == "Just a body.")
    }

    @Test func frontmatterOnlyIsNil() throws {
        let v = try vault()
        try write("---\ntag: PLN\n---\n", tag: "PLN", in: v)
        #expect(TaskContextNote.load(tag: "PLN", scoutDirectory: v) == nil)
    }

    @Test func missingFileAndNilTagAreNil() throws {
        let v = try vault()
        #expect(TaskContextNote.load(tag: "NESTX", scoutDirectory: v) == nil)
        #expect(TaskContextNote.load(tag: nil, scoutDirectory: v) == nil)
    }

    @Test func readGivesThePathBodyAndDates() throws {
        let v = try vault()
        try write("---\ntag: XI7391\nupdated: 2026-12-08\n---\nBody\n", tag: "XI7391", in: v)
        let zone = TimeZone(identifier: "Europe/Prague")!
        let note = try #require(TaskContextNote.read(tag: "XI7391", scoutDirectory: v, timeZone: zone))
        #expect(note.path == "action-items/context/XI7391.md")
        #expect(note.body == "Body")
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = zone
        let updated = try #require(note.frontmatter.updated)
        #expect(NoteFrontmatter.dayString(updated, calendar: calendar, locale: Locale(identifier: "en_US"))
                == "December 8, 2026")
        #expect(TaskContextNote.read(tag: "NESTX", scoutDirectory: v) == nil)
    }

    @Test func loadStripsCRLFFrontmatter() throws {
        let v = try vault()
        try write("---\r\ntag: DETX\r\n---\r\nWaiting on Priya.\r\n", tag: "DETX", in: v)
        #expect(TaskContextNote.load(tag: "DETX", scoutDirectory: v) == "Waiting on Priya.")
    }

    @Test func aFenceInTheBodyAndAnUnclosedFenceStayBody() throws {
        let v = try vault()
        try write("Intro\n---\nmore\n---\n", tag: "PLN", in: v)
        #expect(TaskContextNote.load(tag: "PLN", scoutDirectory: v) == "Intro\n---\nmore\n---")
        try write("---\ntag: PLN\nBody", tag: "PLN", in: v)
        #expect(TaskContextNote.load(tag: "PLN", scoutDirectory: v) == "---\ntag: PLN\nBody")
    }
}
