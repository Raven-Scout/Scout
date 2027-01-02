import Foundation
import Testing
@testable import Scout

/// (Conforms in an extension: Swift 6.2 can reject an actor that takes a
/// `nonisolated protocol` conformance on its declaration.)
private actor StubUndoRunner {
    private(set) var calls: [[String]] = []
    private var answers: [ProcessResult?]

    init(_ answers: [ProcessResult?]) { self.answers = answers }

    fileprivate func answer(_ arguments: [String]) throws -> ProcessResult {
        calls.append(arguments)
        guard !answers.isEmpty, let next = answers.removeFirst() else { throw NoEngine() }
        return next
    }
}

extension StubUndoRunner: ProcessRunner {
    nonisolated func run(executable: URL, arguments: [String], environment: [String: String],
                         workingDirectory: URL?) async throws -> ProcessResult {
        try await answer(arguments)
    }
}

private struct NoEngine: Error {}

/// Undo on "New and changed": the engine's answers (its own contract
/// fixture), what is asked for, and what the sheet is told.
@MainActor
@Suite("KB undo")
struct KBUndoTests {
    private static let vault = URL(fileURLWithPath: "/vault")

    /// One of the documents in the engine's `kb-undo.json`.
    private static func fixture(_ key: String, exit: Int32 = 0) throws -> ProcessResult {
        let url = try #require(Bundle(for: FixtureAnchor.self).url(forResource: "kb-undo", withExtension: "json"))
        let all = try #require(try JSONSerialization.jsonObject(with: Data(contentsOf: url)) as? [String: Any])
        let one = try #require(all[key])
        return ProcessResult(exitCode: exit, stdout: try JSONSerialization.data(withJSONObject: one), stderr: Data())
    }

    private static func refusal(_ code: String) -> ProcessResult {
        ProcessResult(exitCode: 1, stdout: Data(#"{"schema_version": 1, "error": "\#(code)", "message": "refused: x"}"#.utf8),
                      stderr: Data("refused: x".utf8))
    }

    private static func request(notes: [String] = ["knowledge-base/a.md", "knowledge-base/b.md"]) throws -> KBUndoRequest {
        let list = notes.map { KBChangeEntry.Note(path: $0, isPrivate: false) }
        let entry = KBChangeEntry(id: "s2", source: .run(.dreaming), newest: Date(), oldest: Date(),
                                  sentence: "Tidied", saves: 2, notes: list, records: [], saveIDs: ["s2", "s1"])
        return try #require(KBUndoRequest(entry: entry, notes: list))
    }

    private final class Count { var value = 0 }

    private func model(_ runner: StubUndoRunner, after: Count = Count()) throws -> KBUndoModel {
        KBUndoModel(request: try Self.request(), scoutctl: URL(fileURLWithPath: "/engine/scoutctl"), runner: runner,
                    argumentsPrefix: ["-m", "scout"], vault: Self.vault) { after.value += 1 }
    }

    // MARK: - The engine's answers

    @Test("the engine's preview decodes, and each note says in words what happens to it")
    func previewDecodes() throws {
        let report = try KBUndoReport.decode(Self.fixture("preview").stdout)
        #expect(!report.undone)
        #expect(report.files.map(\.action) == [.restored, .moved, .edited, .removed])
        #expect(report.files.map(\.sentence) == [
            "Comes back. It was deleted.", "Moves back to projects.", "1 line out, 1 line back in.",
            "Is removed. It was new.",
        ])
        #expect(report.files[1].oldPath == "knowledge-base/archive/shelf.md")
        #expect(report.files[2].diff?.contains("-The 2nd line.\n+The second line.") == true)
        #expect(report.already == ["knowledge-base/topics/boat.md"])
        #expect(report.refused.isEmpty)
    }

    @Test("the engine's reasons decode, and read as sentences")
    func blockedDecodes() throws {
        let report = try KBUndoReport.decode(Self.fixture("blocked").stdout)
        #expect(report.refused.map(\.path) == [
            "knowledge-base/archive/shelf.md", "knowledge-base/people/priya.md", "knowledge-base/topics/garden.md",
        ])
        #expect(report.refused.allSatisfy { $0.message.hasSuffix(".") && !$0.message.contains("refused") })
    }

    // MARK: - What is asked for

    @Test("an entry's undo names every save and the listed notes; with nothing to name there is none")
    func requestFromAnEntry() throws {
        let request = try Self.request()
        #expect(request.saves == ["s2", "s1"])
        #expect(request.showsLinesAtFirst)
        #expect(request.notes == ["knowledge-base/a.md", "knowledge-base/b.md"])
        let bare = KBChangeEntry(id: "x", source: .other, newest: Date(), oldest: Date(), sentence: "", saves: 1,
                                 notes: [], records: [])
        #expect(KBUndoRequest(entry: bare, notes: [.init(path: "knowledge-base/a.md", isPrivate: false)]) == nil)
        #expect(KBUndoModel.arguments(saves: ["s1"], notes: ["n.md"], vault: Self.vault, write: true)
                == ["kb", "undo", "s1", "--note", "n.md", "--yes", "--json", "--repo", "/vault"])
    }

    @Test("an entry keeps the ids of all its saves, newest first, and an undo is listed as yours")
    func entriesKeepTheirSaves() throws {
        func commit(_ sha: String, _ minute: Int, _ subject: String) -> KBDeltaCommit {
            KBDeltaCommit(sha: sha, subject: subject, paths: [.init(path: "knowledge-base/a.md", label: nil)],
                          date: "2031-03-04T21:0\(minute):00-05:00")
        }
        let entries = KBChanges.entries(from: [
            commit("three", 3, "undo: took back changes to 1 note (save two)"),
            commit("one", 1, "dreaming [21:01]: a"), commit("two", 2, "dreaming [21:02]: b"),
        ])
        #expect(entries.map(\.saveIDs) == [["three"], ["two", "one"]])
        #expect(entries[0].source == .undo)
        #expect(entries[0].source.label == "You")
        #expect(entries[0].sentence == "Took back changes to 1 note (save two)")
    }

    // MARK: - The sheet

    @Test("it looks first and writes only what is left ticked")
    func looksThenUndoes() async throws {
        let runner = StubUndoRunner([try Self.fixture("preview"), try Self.fixture("done")])
        let after = Count()
        let model = try model(runner, after: after)
        #expect(model.state == .looking)
        await model.look()
        #expect(model.chosen.count == 4)
        for path in model.chosen.dropFirst() { model.setIncluded(path, false) }
        await model.undo()
        #expect(model.state == .done(1))
        #expect(after.value == 1)
        let calls = await runner.calls
        #expect(calls.count == 2)
        #expect(calls[0] == ["-m", "scout", "kb", "undo", "s2", "s1", "--note", "knowledge-base/a.md",
                             "--note", "knowledge-base/b.md", "--dry-run", "--json", "--repo", "/vault"])
        #expect(calls[1] == ["-m", "scout", "kb", "undo", "s2", "s1", "--note", "knowledge-base/people/alex.md",
                             "--yes", "--json", "--repo", "/vault"])
    }

    @Test("a preview with notes that can't be undone still shows the rest, whatever the exit code")
    func blockedPreview() async throws {
        let model = try model(StubUndoRunner([try Self.fixture("blocked", exit: 1)]))
        await model.look()
        #expect(model.chosen == ["knowledge-base/people/alex.md", "knowledge-base/topics/new-idea.md"])
    }

    @Test("a reason goes along with the undo only, on one line and no longer than the engine takes")
    func reasonIsSent() async throws {
        let runner = StubUndoRunner([try Self.fixture("preview"), try Self.fixture("done")])
        let model = try model(runner)
        model.reason = "  Priya only covered\nwhile Sam was out. "
        await model.look()
        await model.undo()
        let calls = await runner.calls
        #expect(calls[0].allSatisfy { !$0.hasPrefix("--reason") })
        #expect(calls[1].contains("--reason=Priya only covered while Sam was out."))

        func reasons(_ text: String) -> [String] {
            KBUndoModel.arguments(saves: ["s1"], notes: [], vault: Self.vault, write: true, reason: text)
                .filter { $0.hasPrefix("--reason") }
        }
        #expect(reasons(" \n ").isEmpty)
        #expect(reasons("--yes") == ["--reason=--yes"])

        // The engine counts Unicode scalars: this flag is two.
        model.reason = String(repeating: "🇨🇦", count: 200)
        #expect(model.reason == String(repeating: "🇨🇦", count: 150))
    }

    @Test("giving an undone change back asks for no reason")
    func undoingAnUndo() async throws {
        let note = KBChangeEntry.Note(path: "knowledge-base/a.md", isPrivate: false)
        let entry = KBChangeEntry(id: "u1", source: .undo, newest: Date(), oldest: Date(), sentence: "Took back",
                                  saves: 1, notes: [note], records: [], saveIDs: ["u1"])
        let request = try #require(KBUndoRequest(entry: entry, notes: [note]))
        #expect(request.undoesAnUndo)
        #expect(try !Self.request().undoesAnUndo)
        let runner = StubUndoRunner([try Self.fixture("preview"), try Self.fixture("done")])
        let model = KBUndoModel(request: request, scoutctl: URL(fileURLWithPath: "/e"), runner: runner, vault: Self.vault)
        model.reason = "x"
        await model.look()
        await model.undo()
        #expect(await runner.calls.joined().allSatisfy { !$0.hasPrefix("--reason") })
    }

    @Test("with nothing ticked nothing is asked")
    func nothingChosen() async throws {
        let runner = StubUndoRunner([try Self.fixture("preview")])
        let model = try model(runner)
        await model.look()
        let all = model.chosen
        for path in all { model.setIncluded(path, false) }
        await model.undo()
        #expect(await runner.calls.count == 1)
        for path in all { model.setIncluded(path, true) }
        #expect(model.chosen == all)
    }

    @Test("a note edited between the look and the undo stops it")
    func raced() async throws {
        let after = Count()
        let model = try model(StubUndoRunner([try Self.fixture("preview"), try Self.fixture("blocked", exit: 1)]), after: after)
        await model.look()
        await model.undo()
        #expect(model.state == .failed(.noteChanged))
        #expect(after.value == 0)
    }

    @Test("each refusal is said in plain words")
    func refusals() async throws {
        let cases: [(ProcessResult?, KBUndoFailure)] = [
            (Self.refusal("busy"), .runIsLive), (Self.refusal("git_busy"), .folderBusy),
            (Self.refusal("note_changed"), .noteChanged), (Self.refusal("commit_failed"), .putBack),
            (Self.refusal("commit_unclear"), .unclear), (Self.refusal("first_save"), .firstSave),
            (try Self.fixture("refusal", exit: 2), .other),
            (ProcessResult(exitCode: 2, stdout: Data(), stderr: Data("Error: No such command 'undo'.".utf8)), .engineTooOld),
            (ProcessResult(exitCode: 2, stdout: Data(), stderr: Data("No such option: --reason".utf8)), .engineTooOld),
            (ProcessResult(exitCode: 1, stdout: Data("?".utf8), stderr: Data()), .other),
            (nil, .couldNotStart),
        ]
        for (answer, expected) in cases {
            let model = try model(StubUndoRunner([answer]))
            await model.look()
            #expect(model.state == .failed(expected))
            for word in ["refused", "git", "commit", "scoutctl", "/vault"] {
                #expect(!expected.message.contains(word), "\(expected) says \(word)")
            }
        }
    }

    @Test("an undo whose answer can't be read is never called undone or untouched")
    func unreadableUndo() async throws {
        let after = Count()
        let model = try model(StubUndoRunner([
            try Self.fixture("preview"), ProcessResult(exitCode: 1, stdout: Data(), stderr: Data()),
        ]), after: after)
        await model.look()
        await model.undo()
        #expect(model.state == .failed(.unclear))
        #expect(after.value == 1)
    }
}
