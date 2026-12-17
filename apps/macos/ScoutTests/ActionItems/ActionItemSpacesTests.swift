import Foundation
import Testing
@testable import Scout

@Suite("Action item spaces")
struct ActionItemSpacesTests {
    private func sections(_ text: String = "## 🟡 To Do\n- [ ] [#XI7391] Reply to Priya\n") throws -> [ActionSection] {
        // The parser scans for the document's H1 before reading its sections.
        let document = "# Daily Briefing\n\n" + text
        let parsed = try ActionItemsParser.parse(
            text: document, sourceURL: URL(fileURLWithPath: "/tmp/action-items-2026-12-08.md"),
            sourceBytes: document.utf8.count
        )
        _ = try #require(parsed.sections.first, "The fixture must supply sections to the loader and filter")
        return parsed.sections
    }

    private func load(_ text: String?, sections: [ActionSection]) throws -> [String: String] {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: root) }
        let note = try #require(TaskContextNote.url(for: "XI7391", scoutDirectory: root))
        try FileManager.default.createDirectory(at: note.deletingLastPathComponent(), withIntermediateDirectories: true)
        if let text { try text.write(to: note, atomically: true, encoding: .utf8) }
        return ActionItemSpaces.load(sections, scoutDirectory: root)
    }

    @Test func theNoteDecides() throws {
        #expect(try load("---\nspace: svj\n---\nBody", sections: sections()) == ["XI7391": "svj"])
        let collapsed = try sections("## 🟡 To Do\n<details>\n<summary>Parked</summary>\n\n- [ ] [#XI7391] Reply to Priya\n\n</details>\n")
        #expect(try load("---\nspace: svj\n---\nBody", sections: collapsed) == ["XI7391": "svj"])
    }

    @Test func noSpaceInPersonalStaysAbsent() throws {
        #expect(ActionItemSpaces.resolve(noteSpace: nil) == nil)
        #expect(try load(nil, sections: sections("## 🐾 Personal\n- [ ] [#XI7391] Reply to Priya\n")).isEmpty)
    }

    @Test func noSpaceInUrgentStaysAbsent() throws {
        #expect(ActionItemSpaces.resolve(noteSpace: nil) == nil)
        #expect(ActionItemSpaces.resolve(noteSpace: "two words") == nil)
        #expect(ActionItemSpaces.resolve(noteSpace: "svj\n") == nil)
        #expect(try load(nil, sections: sections("## 🔴 Urgent\n- [ ] [#XI7391] Reply to Priya\n")).isEmpty)
    }

    @Test func readsOnlyTheFrontmatter() throws {
        let huge = "---\nspace: svj\n---\n" + String(repeating: "body\n", count: 420_000) + "space: personal\n"
        #expect(try load(huge, sections: sections()) == ["XI7391": "svj"])
        let unclosed = "---\nspace: svj\n" + String(repeating: "x", count: 4096) + "\n---\n"
        #expect(try load(unclosed, sections: sections()).isEmpty)
        #expect(try load("Body\nspace: personal\n", sections: sections()).isEmpty)
        #expect(try load("---\r\nspace: svj\r\n---\r\nBody", sections: sections()) == ["XI7391": "svj"])
        let multibyte = "---\nspace: work\n---\nA" + String(repeating: "🙂", count: 1200)
        #expect(try load(multibyte, sections: sections()) == ["XI7391": "work"])
        #expect(try load("---\nspace: work\n---", sections: sections()) == ["XI7391": "work"])
    }

    @Test func skipsANamedPipeInPlaceOfANote() throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: root) }
        let note = try #require(TaskContextNote.url(for: "XI7391", scoutDirectory: root))
        try FileManager.default.createDirectory(at: note.deletingLastPathComponent(), withIntermediateDirectories: true)
        try #require(mkfifo(note.path, 0o600) == 0)
        let parsed = try sections()
        #expect(ActionItemSpaces.load(parsed, scoutDirectory: root).isEmpty)
    }

    @Test func ordered() {
        #expect(ActionItemSpaces.ordered(["svj", "personal", "work"]) == ["work", "personal", "svj"])
    }

    @MainActor
    @Test func filteredRowsSurviveAReparseUntilTheNewFactsArrive() throws {
        let day = try #require(BriefingNoteWindow.calendar.date(from: DateComponents(year: 2026, month: 12, day: 8)))
        var facts = BriefingRowFacts(changes: ["XI7391": .changed], day: day,
                                     spaces: ["XI7391": "work"], spaceOptions: ["work"])
        var filter = ActionItemsFilter.default
        filter.space = "work"
        for parsed in [try sections(), try sections("## 🟡 To Do\n- [ ] [#XI7391] Reply to Sam\n")] {
            facts.beginLoading(for: day)
            let rows = ActionItemsView.listSections(parsed, filter: filter, spaces: facts.spaces).flatMap(\.tasks)
            #expect(rows.map(\.shortPrefix) == ["XI7391"])
            #expect(facts.spaceOptions == ["work"])
            #expect(facts.changes["XI7391"] == .changed)
        }
        facts.beginLoading(for: day.addingTimeInterval(86_400))
        #expect(facts == .none)
    }

    @MainActor
    @Test func theSpaceFilterKeepsOneSpace() throws {
        let section = try #require(sections("## 🟡 To Do\n- [ ] [#XI7391] Reply to Priya\n- [ ] [#IOTA] Reply to Sam\n- [ ] [#NTX] Reply to Alex\n").first)
        var filter = ActionItemsFilter.default
        filter.space = "svj"
        let kept = filter.applied(to: section, spaces: ["XI7391": "svj", "IOTA": "work"])
        #expect(kept.tasks.map(\.shortPrefix) == ["XI7391"])
        #expect(filter.applied(to: section).tasks.isEmpty)
        #expect(ActionItemsView.listSections([section], filter: filter, spaces: ["XI7391": "svj"])
            .flatMap(\.tasks).map(\.shortPrefix) == ["XI7391"])
        #expect(ActionItemsView.boardSections([section], filter: filter, spaces: ["XI7391": "svj"])
            .flatMap(\.tasks).map(\.shortPrefix) == ["XI7391"])
        filter.space = nil
        #expect(filter.applied(to: section).tasks.count == 3)
    }
}
