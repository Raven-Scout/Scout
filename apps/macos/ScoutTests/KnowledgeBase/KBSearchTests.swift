import Foundation
import Testing
@testable import Scout

/// The page's one search box (`KBSearch`): notes found by name first, ranked
/// as the map ranked them; then notes found by their text; Scout's own
/// records after every one of the owner's notes; one plain sentence when
/// there is nothing, or only records, to show.
@MainActor
@Suite("KB search ranking")
struct KBSearchTests {

    /// A scout root with a `knowledge-base/` folder holding `files`.
    private func makeKB(_ files: [String: String]) throws -> URL {
        let root = FileManager.default.temporaryDirectory
            .appendingPathComponent("kb-rank-\(UUID().uuidString)")
            .resolvingSymlinksInPath()
        let kb = root.appendingPathComponent("knowledge-base")
        for (path, contents) in files {
            let url = kb.appendingPathComponent(path)
            try FileManager.default.createDirectory(
                at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
            try contents.write(to: url, atomically: true, encoding: .utf8)
        }
        return root
    }

    private func loaded(_ files: [String: String]) async throws -> (KnowledgeBaseService, URL) {
        let root = try makeKB(files)
        let svc = KnowledgeBaseService(scoutDirectory: root, fileEvents: NoopFS())
        await svc.reparseAndWait()
        return (svc, root)
    }

    private func names(_ hits: [KBSearchHit]) -> [String] { hits.map(\.name) }

    // MARK: - Ranking

    @Test("a note found by its name comes before a note found by its text")
    func nameBeforeText() async throws {
        let (svc, root) = try await loaded([
            "projects/aaa-plan.md": "# Plan\n\nThe widget rollout is mentioned here, and widget again.\n",
            "projects/widget.md": "# Widget\n\nAbout the thing itself.\n",
        ])
        defer { try? FileManager.default.removeItem(at: root) }
        // Alphabetically the text hit would come first; by kind it doesn't.
        #expect(names(svc.search("widget").all) == ["widget", "aaa-plan"])
    }

    @Test("name hits rank whole name, then start, then start of a word, then anywhere")
    func nameRankOrder() {
        #expect(KBSearch.nameRank(name: "demo", path: "knowledge-base/projects/demo.md", term: "demo") == 0)
        #expect(KBSearch.nameRank(name: "demo-plan", path: "knowledge-base/projects/demo-plan.md", term: "demo") == 1)
        #expect(KBSearch.nameRank(name: "the-demo", path: "knowledge-base/projects/the-demo.md", term: "demo") == 2)
        #expect(KBSearch.nameRank(name: "nodemos", path: "knowledge-base/projects/nodemos.md", term: "demo") == 3)
        #expect(KBSearch.nameRank(name: "alex", path: "knowledge-base/demo/alex.md", term: "demo") == 4)
        #expect(KBSearch.nameRank(name: "alex", path: "knowledge-base/people/alex.md", term: "demo") == nil)
        // The knowledge base's own folder doesn't make every note a hit.
        #expect(KBSearch.nameRank(name: "alex", path: "knowledge-base/people/alex.md", term: "know") == nil)
    }

    @Test("among text hits, more matches rank first; ties go by name")
    func textByCount() {
        let hits = [
            KBSearchHit(path: "knowledge-base/topics/b.md", name: "b", snippet: "", match: .text(count: 1)),
            KBSearchHit(path: "knowledge-base/topics/c.md", name: "c", snippet: "", match: .text(count: 4)),
            KBSearchHit(path: "knowledge-base/topics/a.md", name: "a", snippet: "", match: .text(count: 1)),
            KBSearchHit(path: "knowledge-base/topics/z.md", name: "z", snippet: "", match: .name(rank: 3)),
        ]
        #expect(names(KBSearch.rank(hits)) == ["z", "c", "a", "b"])
    }

    @Test("equal name hits go to the note with more links")
    func nameTiesByLinks() {
        let hits = [
            KBSearchHit(path: "knowledge-base/people/alex-b.md", name: "alex-b", snippet: "", match: .name(rank: 1)),
            KBSearchHit(path: "knowledge-base/people/alex-a.md", name: "alex-a", snippet: "", match: .name(rank: 1)),
        ]
        let degree = ["knowledge-base/people/alex-b.md": 5, "knowledge-base/people/alex-a.md": 1]
        #expect(names(KBSearch.rank(hits, degree: degree)) == ["alex-b", "alex-a"])
    }

    @Test("Scout's records come after every one of the owner's notes, even a better match")
    func recordsLast() async throws {
        let (svc, root) = try await loaded([
            "session-log/widget.md": "# Widget\n\nA record whose name is the query.\n",
            "people/alex.md": "# Alex\n\nWorks on the widget now and then.\n",
            "projects/demo.md": "# Demo\n\nShips the widget.\n",
        ])
        defer { try? FileManager.default.removeItem(at: root) }
        let results = svc.search("widget")
        #expect(names(results.notes) == ["alex", "demo"])
        #expect(names(results.records) == ["widget"])
        #expect(names(results.all) == ["alex", "demo", "widget"])
        #expect(results.message == nil)
    }

    @Test("there is no cut-off: a common word reaches the owner's notes past many records")
    func noCutOff() async throws {
        var files: [String: String] = ["projects/demo.md": "# Demo\n\nThe needle is here.\n"]
        for i in 0..<40 { files["session-log/day-\(i).md"] = "# Day\n\nneedle\n" }
        let (svc, root) = try await loaded(files)
        defer { try? FileManager.default.removeItem(at: root) }
        let results = svc.search("needle")
        #expect(results.all.count == 41)
        #expect(results.all.first?.name == "demo")
    }

    @Test("each hit carries its note's first paragraph")
    func hitsCarrySummary() async throws {
        let (svc, root) = try await loaded([
            "projects/demo.md": "---\ntype: project\n---\n# Demo\n\nThe example team's demo project.\n\nLater, the needle.\n",
        ])
        defer { try? FileManager.default.removeItem(at: root) }
        #expect(svc.search("needle").all.first?.snippet == "The example team's demo project.")
        #expect(svc.search("demo").all.first?.snippet == "The example team's demo project.")
    }

    // MARK: - Nothing, or only records (Review Focus 4)

    @Test("no hits: one plain sentence")
    func noHits() async throws {
        let (svc, root) = try await loaded(["projects/demo.md": "# Demo\n\nNothing to see.\n"])
        defer { try? FileManager.default.removeItem(at: root) }
        let results = svc.search("zzqq")
        #expect(results.isEmpty)
        #expect(results.message == "No note's name or text has \u{201C}zzqq\u{201D}.")
    }

    @Test("hits only in Scout's records: the sentence says so, and the records still show")
    func recordsOnly() async throws {
        let (svc, root) = try await loaded([
            "projects/demo.md": "# Demo\n\nNothing to see.\n",
            "session-log/day.md": "# Day\n\nThe needle was logged here.\n",
        ])
        defer { try? FileManager.default.removeItem(at: root) }
        let results = svc.search("needle")
        #expect(results.notes.isEmpty)
        #expect(names(results.records) == ["day"])
        #expect(results.message == "None of your notes has \u{201C}needle\u{201D}. Some of Scout's own records do.")
        #expect(KBSearchResults.recordsHeading == "In Scout's records")
    }

    @Test("a query under two letters asks for more, and finds nothing")
    func tooShort() {
        let results = KBSearch.search("a", tree: [], index: .empty)
        #expect(results.isEmpty)
        #expect(results.message == "Type two letters or more to search.")
        #expect(!KBSearch.isSearchable(" a "))
        #expect(KBSearch.isSearchable("ab"))
    }

    @Test("a vault with none of the owner's folders has no records to put last")
    func ungroupedVaultHasNoRecords() async throws {
        let (svc, root) = try await loaded(["alpha.md": "# Alpha\n\nneedle\n", "beta.md": "# Beta\n\nneedle\n"])
        defer { try? FileManager.default.removeItem(at: root) }
        let results = svc.search("needle")
        #expect(names(results.notes) == ["alpha", "beta"])
        #expect(results.records.isEmpty)
        #expect(results.message == nil)
    }

    @Test("a hit says where it lives in words, not as a path")
    func placeInWords() {
        #expect(KBSearchHit.place("knowledge-base/projects/demo-project/demo-project.md") == "projects › demo project")
        #expect(KBSearchHit.place("notes/inbox.md") == "notes")
        #expect(KBSearchHit.place("top.md") == "")
    }
}
