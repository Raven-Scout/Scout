import Foundation
import Testing
@testable import Scout

// MARK: - Test doubles (shared with QuestionsWriterTests)

/// One canned result per call (the last repeats), recording every call's arguments.
/// (Conforms in an extension: see `LabRecordingRunner`.)
actor QuestionsStubRunner {
    private var results: [ProcessResult]
    private var arguments: [[String]] = []

    init(_ results: [ProcessResult]) { self.results = results }

    func recorded() -> [[String]] { arguments }

    fileprivate func next(_ args: [String]) -> ProcessResult {
        arguments.append(args)
        return results.count > 1 ? results.removeFirst() : results[0]
    }
}

extension QuestionsStubRunner: ProcessRunner {
    nonisolated func run(
        executable: URL, arguments: [String], environment: [String: String], workingDirectory: URL?
    ) async throws -> ProcessResult {
        await next(arguments)
    }
}

/// Lets a test push file events by hand, per watched folder.
final class QuestionsPushedEvents: FileSystemEventSource, @unchecked Sendable {
    private var continuations: [AsyncStream<FileSystemEvent>.Continuation] = []
    private(set) var watched: [URL] = []
    func events(for url: URL) -> AsyncStream<FileSystemEvent> {
        watched.append(url)
        return AsyncStream { continuation in self.continuations.append(continuation) }
    }
    func emit(_ url: URL) {
        continuations.forEach { $0.yield(FileSystemEvent(url: url, kind: .modified)) }
    }
}

enum QuestionsTestData {
    static func fixtureData() throws -> Data { try QuestionsContractTests.sharedFixture() }

    static func ok(_ data: Data) -> ProcessResult { ProcessResult(exitCode: 0, stdout: data, stderr: Data()) }

    static func failed(_ code: Int32, _ stderr: String) -> ProcessResult {
        ProcessResult(exitCode: code, stdout: Data(), stderr: Data(stderr.utf8))
    }

    static let empty = Data(#"""
    {"schema_version":1,"kinds":[],"counts":{"open":0,"snoozed":0,"waiting":0},"questions":[],"malformed":[],"reasked":[]}
    """#.utf8)
}

@MainActor
func waitUntilQuestions(_ condition: () async -> Bool) async -> Bool {
    for _ in 0..<100 {
        if await condition() { return true }
        try? await Task.sleep(nanoseconds: 50_000_000)
    }
    return false
}

private let vault = URL(fileURLWithPath: "/tmp/questions-service-vault")
private let prefix = ["--vault", "/tmp/questions-service-vault"]

@MainActor
private func makeService(
    runner: any ProcessRunner,
    engine: URL? = URL(fileURLWithPath: "/usr/bin/scoutctl"),
    events: any FileSystemEventSource = QuestionsPushedEvents(),
    at root: URL = vault
) -> QuestionsService {
    QuestionsService(scoutctl: { engine }, argumentsPrefix: prefix, runner: runner, vault: root, fileEvents: events)
}

// MARK: - Tests

@MainActor
@Suite("QuestionsService")
struct QuestionsServiceTests {
    @Test func theFixtureLoadsAndSplitsByState() async throws {
        let runner = QuestionsStubRunner([QuestionsTestData.ok(try QuestionsTestData.fixtureData())])
        let service = makeService(runner: runner)
        #expect(service.availability == .loading)
        await service.refresh()
        #expect(service.availability == .ready)
        let doc = try QuestionsContractTests.fixture()
        #expect(service.document == doc)
        #expect(await runner.recorded() == [prefix + ["questions", "list", "--json"]])

        // Each group keeps the document's order.
        #expect(service.open.map(\.id) == doc.questions.filter { $0.state == .open }.map(\.id))
        #expect(service.open.count == 5)
        #expect(service.snoozed.map(\.id) == ["q-03a5c0c22d59"])
        #expect(service.waiting.map(\.id) == ["q-fa89c7af0d6f", "q-4d7303e57005", "q-b9bdfa54d7e2"])
        #expect(service.waiting.map(\.state) == [.dismissed, .answered, .deciding])
        #expect(QuestionsService.openCount(service.document) == 5)
    }

    @Test func theBadgeIsTheOpenCountFromAGoodReadOnly() throws {
        let doc = try QuestionsContractTests.fixture()
        #expect(AppState.questionsBadge(doc, .ready) == 5)
        #expect(AppState.questionsBadge(doc, .loading) == 5)
        // A stale count is worse than none.
        #expect(AppState.questionsBadge(doc, .failed("busy")) == 0)
        #expect(AppState.questionsBadge(doc, .engineUnavailable) == 0)
        #expect(AppState.questionsBadge(doc, .engineTooOld) == 0)
        #expect(AppState.questionsBadge(nil, .loading) == 0)
    }

    @Test func anOldEngineIsEngineTooOld() async {
        let stderr = "Usage: scoutctl [OPTIONS] COMMAND [ARGS]...\nError: No such command 'questions'."
        let service = makeService(runner: QuestionsStubRunner([QuestionsTestData.failed(2, stderr)]))
        await service.refresh()
        #expect(service.availability == .engineTooOld)
        #expect(service.document == nil)
        #expect(service.open.isEmpty)
    }

    @Test func aGatedEngineIsUnavailableAndRunsNothing() async {
        let runner = QuestionsStubRunner([QuestionsTestData.ok(QuestionsTestData.empty)])
        let service = makeService(runner: runner, engine: nil)
        await service.refresh()
        #expect(service.availability == .engineUnavailable)
        #expect(await runner.recorded().isEmpty)
    }

    @Test func aFailedReadKeepsTheLastDocument() async throws {
        let runner = QuestionsStubRunner([
            QuestionsTestData.ok(try QuestionsTestData.fixtureData()),
            QuestionsTestData.failed(1, "Traceback\nError: questions lock busy\n"),
        ])
        let service = makeService(runner: runner)
        await service.refresh()
        let before = try #require(service.document)
        await service.refresh()
        #expect(service.document == before)
        #expect(service.open.count == 5)
        #expect(service.availability == .failed("Error: questions lock busy"))
    }

    @Test func aNewerSchemaFailsAndKeepsTheLastDocument() async throws {
        let future = Data(#"{"schema_version":2}"#.utf8)
        let runner = QuestionsStubRunner([QuestionsTestData.ok(try QuestionsTestData.fixtureData()), QuestionsTestData.ok(future)])
        let service = makeService(runner: runner)
        await service.refresh()
        let before = service.document
        await service.refresh()
        #expect(service.document == before)
        if case .failed = service.availability {} else { Issue.record("expected .failed, got \(service.availability)") }
    }

    @Test func itWatchesTheFoldersQuestionsLiveIn() async {
        let events = QuestionsPushedEvents()
        let service = makeService(runner: QuestionsStubRunner([QuestionsTestData.ok(QuestionsTestData.empty)]), events: events)
        service.start()
        #expect(Set(events.watched.map(\.path)) == Set(["knowledge-base", "action-items", "inbox", ".scout-state"]
            .map { vault.appendingPathComponent($0).path }))
    }

    @Test func aFileEventUnderTheInboxTriggersOneReRead() async throws {
        let runner = QuestionsStubRunner([QuestionsTestData.ok(QuestionsTestData.empty), QuestionsTestData.ok(try QuestionsTestData.fixtureData())])
        let events = QuestionsPushedEvents()
        let service = makeService(runner: runner, events: events)
        service.start()
        #expect(await waitUntilQuestions { await runner.recorded().count == 1 })

        // A burst of writes to the answers inbox is one re-read, not three.
        for _ in 0..<3 { events.emit(vault.appendingPathComponent(VaultLayout.answersInbox)) }
        #expect(await waitUntilQuestions { await runner.recorded().count == 2 })
        try await Task.sleep(nanoseconds: 600_000_000)
        #expect(await runner.recorded().count == 2)
        #expect(service.open.count == 5)
    }

    @Test func onlyTheQuestionsStateFileCountsUnderScoutState() async throws {
        let runner = QuestionsStubRunner([QuestionsTestData.ok(QuestionsTestData.empty)])
        let events = QuestionsPushedEvents()
        let service = makeService(runner: runner, events: events)
        service.start()
        #expect(await waitUntilQuestions { await runner.recorded().count == 1 })

        events.emit(vault.appendingPathComponent(".scout-state/repo-sync.json"))
        try await Task.sleep(nanoseconds: 600_000_000)
        #expect(await runner.recorded().count == 1)

        events.emit(vault.appendingPathComponent(QuestionsWriter.statePath))
        #expect(await waitUntilQuestions { await runner.recorded().count == 2 })
    }

    @Test func whichChangesCount() {
        let root = "/v"
        func counts(_ rel: String) -> Bool { QuestionsService.changesQuestions(URL(fileURLWithPath: "/v/" + rel), vault: root) }
        #expect(counts("knowledge-base/work/projects/client-renewals.md"))
        #expect(counts("action-items/2026-12-14.md"))
        #expect(counts("inbox/answers.md"))
        #expect(counts(".scout-state/questions.json"))
        #expect(!counts(".scout-state/repo-sync.json"))
        #expect(!counts(".scout-cache/questions-asked.json"))
        #expect(!counts("reports/weekly.md"))
        #expect(!counts("knowledge-base-old/x.md"))
        // A deleted file can't be resolved, so its `/private` form is read like the vault's.
        #expect(QuestionsService.changesQuestions(URL(fileURLWithPath: "/private/var/v/inbox/answers.md"), vault: "/var/v"))
    }

    /// FSEvents reports real paths: a vault reached through a symlink still refreshes.
    @Test func aSymlinkedVaultRefreshesOnRealPathEvents() async throws {
        let fm = FileManager.default
        let base = fm.temporaryDirectory.appendingPathComponent("questions-symlink-\(UUID().uuidString)", isDirectory: true)
        defer { try? fm.removeItem(at: base) }
        let real = base.appendingPathComponent("real-vault", isDirectory: true)
        let inbox = real.appendingPathComponent("inbox", isDirectory: true)
        try fm.createDirectory(at: inbox, withIntermediateDirectories: true)
        let answers = inbox.appendingPathComponent("answers.md")
        try Data("# Answers\n".utf8).write(to: answers)
        let link = base.appendingPathComponent("linked-vault")
        try fm.createSymbolicLink(at: link, withDestinationURL: real)

        let runner = QuestionsStubRunner([QuestionsTestData.ok(QuestionsTestData.empty)])
        let events = QuestionsPushedEvents()
        let service = makeService(runner: runner, events: events, at: link)
        service.start()
        #expect(await waitUntilQuestions { await runner.recorded().count == 1 })
        events.emit(URL(fileURLWithPath: "/private" + answers.resolvingSymlinksInPath().path))
        #expect(await waitUntilQuestions { await runner.recorded().count == 2 })
    }
}
