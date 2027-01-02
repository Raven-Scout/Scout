import Foundation
import Testing
@testable import Scout

/// (Conforms in an extension: Swift 6.2 can reject an actor that takes a
/// `nonisolated protocol` conformance on its declaration.)
private actor StubDeltaRunner {
    private(set) var calls: [[String]] = []
    private var respond: @Sendable ([String]) throws -> ProcessResult

    init(respond: @escaping @Sendable ([String]) throws -> ProcessResult) {
        self.respond = respond
    }

    func recordedCalls() -> [[String]] { calls }
    func setResponse(_ respond: @escaping @Sendable ([String]) throws -> ProcessResult) { self.respond = respond }

    fileprivate func answer(_ arguments: [String]) throws -> ProcessResult {
        calls.append(arguments)
        return try respond(arguments)
    }
}

extension StubDeltaRunner: ProcessRunner {
    nonisolated func run(
        executable: URL,
        arguments: [String],
        environment: [String: String],
        workingDirectory: URL?
    ) async throws -> ProcessResult {
        try await answer(arguments)
    }
}

private struct NoEngine: Error {}

/// A clock the test moves.
private final class TestClock: @unchecked Sendable {
    var now: Date
    init(_ now: Date) { self.now = now }
}

private func ok(_ json: String) -> ProcessResult {
    ProcessResult(exitCode: 0, stdout: Data(json.utf8), stderr: Data())
}

private func failed(_ code: Int32, _ stderr: String) -> ProcessResult {
    ProcessResult(exitCode: code, stdout: Data(), stderr: Data(stderr.utf8))
}

/// One save, in the engine's shape, of one invented note.
private func saveJSON(sha: String, subject: String, date: String,
                      path: String = "knowledge-base/projects/the-demo/the-demo.md") -> String {
    """
    {"sha": "\(sha)", "subject": "\(subject)", "author": "Scout Bot",
     "paths": [{"path": "\(path)", "label": {"path": "\(path)", "visibility": "normal", "local_only": false}}],
     "diff": null, "shallow_boundary": false, "date": "\(date)"}
    """
}

/// The service behind "New and changed": what it asks the engine, what the
/// page is told while it waits and when it fails, and what "since you last
/// looked" means across visits.
@MainActor
@Suite("KB new and changed: the service")
struct KBChangesServiceTests {
    private let vault = URL(fileURLWithPath: "/vault")
    private let start = Date(timeIntervalSince1970: 1_930_000_000)

    private func defaults() throws -> UserDefaults {
        try #require(UserDefaults(suiteName: "kb-changes-\(UUID().uuidString)"))
    }

    private func service(_ runner: StubDeltaRunner, _ defaults: UserDefaults, _ clock: TestClock,
                         prefix: [String] = []) -> KBChangesService {
        KBChangesService(scoutctl: URL(fileURLWithPath: "/engine/scoutctl"), runner: runner,
                         argumentsPrefix: prefix, vault: vault, defaults: defaults, now: { clock.now })
    }

    private var oneSave: String {
        "[" + saveJSON(sha: "a", subject: "dreaming [21:04]: tidied the demo notes",
                       date: "2031-03-04T21:04:55-05:00") + "]"
    }

    // MARK: - Asking the engine

    @Test("the engine is asked as the owner, for JSON, for this Scout folder")
    func asksTheEngine() async throws {
        #expect(KBChangesService.deltaArguments(vault: vault, since: "48h")
                == ["kb", "delta", "--since", "48h", "--reader", "owner", "--json", "--repo", "/vault"])

        let json = oneSave
        let runner = StubDeltaRunner { _ in ok(json) }
        let svc = service(runner, try defaults(), TestClock(start), prefix: ["-m", "scout"])
        #expect(svc.state == .idle)
        await svc.refreshAndWait()

        let calls = await runner.recordedCalls()
        #expect(calls == [["-m", "scout"] + KBChangesService.deltaArguments(vault: vault, since: "48h")])
        #expect(svc.state == .loaded)
        #expect(svc.entries.map(\.id) == ["a"])
        #expect(svc.entries.first?.sentence == "Tidied the demo notes")
        #expect(svc.windowHours == 48)
        #expect(svc.refreshProblem == nil)
    }

    @Test("while the first read runs the page is told it is loading, not that nothing changed")
    func loadingBeforeTheFirstAnswer() async throws {
        let json = oneSave
        let runner = StubDeltaRunner { _ in ok(json) }
        let svc = service(runner, try defaults(), TestClock(start))
        svc.refresh()
        #expect(svc.state == .loading)
        #expect(svc.entries.isEmpty)
        await svc.refreshAndWait()
        #expect(svc.state == .loaded)
    }

    @Test("an empty answer is a loaded, empty list")
    func emptyAnswer() async throws {
        let runner = StubDeltaRunner { _ in ok("[]") }
        let svc = service(runner, try defaults(), TestClock(start))
        await svc.refreshAndWait()
        #expect(svc.state == .loaded)
        #expect(svc.entries.isEmpty)
    }

    // MARK: - Failing

    @Test("a failed first read says why, in words a person can read")
    func firstReadFails() async throws {
        let cases: [(@Sendable ([String]) throws -> ProcessResult, KBChangesService.Failure)] = [
            ({ _ in failed(2, "Error: No such command 'delta'.") }, .engineTooOld),
            ({ _ in failed(2, "error: not a git repository: /vault") }, .noHistory),
            ({ _ in failed(1, "Traceback (most recent call last)") }, .engineError),
            ({ _ in ok(#"{"refused": "not for you"}"#) }, .unreadableAnswer),
            ({ _ in throw NoEngine() }, .couldNotStart),
        ]
        for (respond, expected) in cases {
            let svc = service(StubDeltaRunner(respond: respond), try defaults(), TestClock(start))
            await svc.refreshAndWait()
            #expect(svc.state == .failed(expected))
            #expect(svc.entries.isEmpty)
            // No engine words, paths or codes in what the page says.
            let message = expected.message
            #expect(message.hasSuffix("."))
            for word in ["scoutctl", "kb delta", "exit", "/vault", "git", "JSON", "stderr"] {
                #expect(!message.contains(word), "\(expected) says \(word)")
            }
        }
    }

    @Test("a failed first read doesn't count as a look")
    func failureIsNotALook() async throws {
        let store = try defaults()
        let svc = service(StubDeltaRunner { _ in failed(1, "boom") }, store, TestClock(start))
        svc.look(visit: UUID())
        await svc.refreshAndWait()
        #expect(svc.lastLooked == nil)
    }

    @Test("a failed read behind a list keeps the list, and says the check failed")
    func laterReadFails() async throws {
        let json = oneSave
        let runner = StubDeltaRunner { _ in ok(json) }
        let svc = service(runner, try defaults(), TestClock(start))
        await svc.refreshAndWait()
        await runner.setResponse { _ in failed(1, "boom") }
        await svc.refreshAndWait()
        #expect(svc.state == .loaded)
        #expect(svc.entries.map(\.id) == ["a"])
        #expect(svc.refreshProblem == .engineError)
        #expect(!svc.isRefreshing)

        // The next good read clears it and brings what is new.
        let two = "[" + saveJSON(sha: "b", subject: "scout: fixed a link", date: "2031-03-05T09:00:00-05:00")
            + "," + saveJSON(sha: "a", subject: "dreaming [21:04]: tidied the demo notes",
                             date: "2031-03-04T21:04:55-05:00") + "]"
        await runner.setResponse { _ in ok(two) }
        await svc.refreshAndWait()
        #expect(svc.refreshProblem == nil)
        #expect(svc.entries.map(\.id) == ["b", "a"])
    }

    // MARK: - Reading again

    @Test("a list just read isn't read again; an old one is, with the list kept on screen meanwhile")
    func readsAgainOnlyWhenStale() async throws {
        let json = oneSave
        let runner = StubDeltaRunner { _ in ok(json) }
        let clock = TestClock(start)
        let svc = service(runner, try defaults(), clock)
        let visit = UUID()
        svc.look(visit: visit)
        await svc.refreshAndWait()
        var calls = await runner.recordedCalls()
        #expect(calls.count == 1, "the look's own read, not a second one")

        // Back on screen ten seconds later: nothing is read.
        clock.now = start.addingTimeInterval(10)
        svc.look(visit: visit)
        #expect(!svc.isRefreshing)
        svc.refreshIfStale(maxAge: 30)
        #expect(!svc.isRefreshing)

        // A minute and a half on, it is.
        clock.now = start.addingTimeInterval(90)
        svc.refreshIfStale(maxAge: 30)
        #expect(svc.isRefreshing)
        #expect(svc.state == .loaded, "the list stays on screen while it is read again")
        #expect(svc.entries.map(\.id) == ["a"])
        await svc.refreshAndWait()
        calls = await runner.recordedCalls()
        #expect(calls.count == 2)
        #expect(!svc.isRefreshing)
    }

    // MARK: - Since you last looked

    @Test("a first look marks nothing; the next visit marks what came after the list was last on screen")
    func lastLookedAcrossVisits() async throws {
        let json = oneSave
        let runner = StubDeltaRunner { _ in ok(json) }
        let clock = TestClock(start)
        let store = try defaults()
        let svc = service(runner, store, clock)
        #expect(svc.lastLooked == nil)

        // First visit ever.
        let first = UUID()
        svc.look(visit: first)
        await svc.refreshAndWait()
        #expect(svc.newSince == nil)
        #expect(svc.lastLooked == start)

        // Still the same visit, a few minutes on (back from a note): what
        // counts as new hasn't moved, though the list was read again.
        clock.now = start.addingTimeInterval(600)
        svc.look(visit: first)
        await svc.refreshAndWait()
        #expect(svc.newSince == nil)
        #expect(svc.lastLooked == start.addingTimeInterval(600))

        // A new visit an hour later: new is what came after the last read.
        clock.now = start.addingTimeInterval(4200)
        svc.look(visit: UUID())
        #expect(svc.newSince == start.addingTimeInterval(600))
        await svc.refreshAndWait()
        #expect(svc.newSince == start.addingTimeInterval(600))
    }

    @Test("the last look is kept between launches")
    func lastLookedIsStored() async throws {
        let json = oneSave
        let store = try defaults()
        let clock = TestClock(start)
        let svc = service(StubDeltaRunner { _ in ok(json) }, store, clock)
        svc.look(visit: UUID())
        await svc.refreshAndWait()

        // The app again, a day later.
        clock.now = start.addingTimeInterval(24 * 3600)
        let again = service(StubDeltaRunner { _ in ok(json) }, store, clock)
        again.look(visit: UUID())
        #expect(again.newSince == start)
    }

    @Test("after days away the page asks back to the last look, up to a week")
    func asksBackToTheLastLook() async throws {
        let json = oneSave
        let store = try defaults()
        let clock = TestClock(start)
        let runner = StubDeltaRunner { _ in ok(json) }
        let svc = service(runner, store, clock)
        svc.look(visit: UUID())
        await svc.refreshAndWait()

        clock.now = start.addingTimeInterval(4 * 24 * 3600)
        svc.look(visit: UUID())
        await svc.refreshAndWait()
        var calls = await runner.recordedCalls()
        #expect(calls.last == KBChangesService.deltaArguments(vault: vault, since: "97h"))
        #expect(svc.windowHours == 97)

        clock.now = start.addingTimeInterval(40 * 24 * 3600)
        svc.look(visit: UUID())
        await svc.refreshAndWait()
        calls = await runner.recordedCalls()
        #expect(calls.last == KBChangesService.deltaArguments(vault: vault, since: "168h"))
    }

    // MARK: - Where the page gets it

    @Test("the privacy service hands out one feed, kept for the app's life")
    func oneFeedForThePage() {
        let privacy = KBPrivacyLabelService(scoutctl: URL(fileURLWithPath: "/engine/scoutctl"),
                                            runner: StubDeltaRunner { _ in ok("[]") }, vault: vault)
        #expect(privacy.changes === privacy.changes)
        #expect(privacy.changes.state == .idle)
    }
}

/// The page with no note open, as it is drawn: what changed, with the map
/// and the health report as links, and the map offered when the list can't
/// be read.
@MainActor
@Suite("KB new and changed: the page", .serialized)
struct KBChangesPageTests {
    private func loadedKB(_ vault: SmokeVault) async -> KnowledgeBaseService {
        let svc = vault.state.knowledgeBaseService
        svc.load()
        await svc.reparseAndWait()
        return svc
    }

    private func feed(_ svc: KnowledgeBaseService, _ runner: StubDeltaRunner) throws -> KBChangesService {
        KBChangesService(scoutctl: URL(fileURLWithPath: "/engine/scoutctl"), runner: runner,
                         vault: svc.scoutDirectory,
                         defaults: try #require(UserDefaults(suiteName: "kb-changes-page-\(UUID().uuidString)")))
    }

    @Test("with no note open the page lists what changed, each note by name, with Map and Note health as links")
    func landingListsWhatChanged() async throws {
        let vault = try SmokeVault(); defer { vault.tearDown() }
        let svc = await loadedKB(vault)
        let alex = try #require(svc.tree.flatMap(\.allFiles).first { $0.displayName == "alex" })
        let json = "[" + saveJSON(sha: "a", subject: "dreaming [21:04]: tidied the demo notes",
                                  date: "2031-03-04T21:04:55-05:00", path: alex.relativePath) + "]"
        let changes = try feed(svc, StubDeltaRunner { _ in ok(json) })
        await changes.refreshAndWait()
        #expect(svc.overviewPane == .changes)

        let tree = await LiveAccessibilityTree(
            KBOverviewView(service: svc, onNavigate: { _ in }, changes: changes),
            size: CGSize(width: 900, height: 700))
        defer { tree.close() }
        let nodes = await tree.nodes { $0.shows("Tidied the demo notes") }
        #expect(nodes.shows("New and changed"))
        #expect(nodes.shows("Tidied the demo notes"))
        #expect(nodes.shows("alex"))
        #expect(nodes.shows(CommitFamily.dreaming.displayName))
        #expect(nodes.shows("Map"))
        #expect(nodes.shows("Note health"))
        #expect(nodes.shows("Undo: Tidied the demo notes"))
        // The save's own prefix is not on screen.
        #expect(!nodes.shows("dreaming [21:04]"))
    }

    @Test("when the list can't be read the page says so and offers the map")
    func failureOffersTheMap() async throws {
        let vault = try SmokeVault(); defer { vault.tearDown() }
        let svc = await loadedKB(vault)
        let changes = try feed(svc, StubDeltaRunner { _ in failed(1, "boom") })
        await changes.refreshAndWait()
        #expect(changes.state == .failed(.engineError))

        let tree = await LiveAccessibilityTree(
            KBOverviewView(service: svc, onNavigate: { _ in }, changes: changes),
            size: CGSize(width: 900, height: 700))
        defer { tree.close() }
        // The view's own look reads again, and fails again.
        let nodes = await tree.nodes { $0.shows("Open the Map") }
        #expect(nodes.shows("Couldn't read what changed"))
        #expect(nodes.shows(KBChangesService.Failure.engineError.message))
        #expect(nodes.shows("Try again"))
        #expect(nodes.shows("Open the Map"))
        #expect(!nodes.shows("boom"))
    }
}
