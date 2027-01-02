import Testing
import Foundation
@testable import Scout

private func fixture(_ name: String) throws -> Data {
    let url = try #require(Bundle(for: FixtureAnchor.self).url(forResource: name, withExtension: "json"))
    return try Data(contentsOf: url)
}

private func ok(_ data: Data) -> ProcessResult { ProcessResult(exitCode: 0, stdout: data, stderr: Data()) }

private func failed(_ code: Int32, _ stderr: String) -> ProcessResult {
    ProcessResult(exitCode: code, stdout: Data(), stderr: Data(stderr.utf8))
}

private let noSuchUses = failed(2, "Usage: scoutctl lab [OPTIONS] COMMAND [ARGS]...\nError: No such command 'uses'.")

private func isUses(_ arguments: [String]) -> Bool { arguments.suffix(3) == ["lab", "uses", "--json"] }

/// One canned result per call (the last repeats), recording every call's arguments.
/// `lab uses`, read behind each good list read, has its own results and its own record.
/// (Both runners here conform in an extension: Swift 6.2 can reject an actor that takes a
/// `nonisolated protocol` conformance on its declaration.)
private actor StubLabRunner {
    private var results: [ProcessResult]
    private var arguments: [[String]] = []
    private var usesResults: [ProcessResult]
    private var usesArguments: [[String]] = []

    init(_ results: [ProcessResult], uses: [ProcessResult] = [noSuchUses]) {
        self.results = results
        self.usesResults = uses
    }

    func recorded() -> [[String]] { arguments }

    func recordedUses() -> [[String]] { usesArguments }

    private func next(_ args: [String]) -> ProcessResult {
        if isUses(args) {
            usesArguments.append(args)
            return usesResults.count > 1 ? usesResults.removeFirst() : usesResults[0]
        }
        arguments.append(args)
        return results.count > 1 ? results.removeFirst() : results[0]
    }
}

extension StubLabRunner: ProcessRunner {
    nonisolated func run(
        executable: URL, arguments: [String], environment: [String: String], workingDirectory: URL?
    ) async throws -> ProcessResult {
        await next(arguments)
    }
}

/// Every call waits until the test lets one through; counts calls and overlap.
private actor GatedLabRunner {
    private let result: ProcessResult
    private(set) var calls = 0
    private(set) var maxConcurrent = 0
    private var running = 0
    private var permits = 0
    private var waiting: [CheckedContinuation<Void, Never>] = []

    init(_ result: ProcessResult) { self.result = result }

    func release() {
        if waiting.isEmpty { permits += 1 } else { waiting.removeFirst().resume() }
    }

    func callCount() -> Int { calls }

    private func pass() async {
        calls += 1
        running += 1
        maxConcurrent = max(maxConcurrent, running)
        if permits > 0 {
            permits -= 1
        } else {
            await withCheckedContinuation { waiting.append($0) }
        }
        running -= 1
    }
}

extension GatedLabRunner: ProcessRunner {
    nonisolated func run(
        executable: URL, arguments: [String], environment: [String: String], workingDirectory: URL?
    ) async throws -> ProcessResult {
        if isUses(arguments) { return noSuchUses }
        await pass()
        return result
    }
}

/// Answers the list at once; each `lab uses` waits for the test to give it its answer.
private actor HeldUsesRunner {
    private let list: ProcessResult
    private var waiting: [CheckedContinuation<ProcessResult, Never>] = []
    private var usesCalls = 0

    init(list: ProcessResult) { self.list = list }

    func callCount() -> Int { usesCalls }
    func held() -> Int { waiting.count }

    func answer(_ result: ProcessResult) { waiting.removeFirst().resume(returning: result) }

    private func next(_ args: [String]) async -> ProcessResult {
        guard isUses(args) else { return list }
        usesCalls += 1
        return await withCheckedContinuation { waiting.append($0) }
    }
}

extension HeldUsesRunner: ProcessRunner {
    nonisolated func run(
        executable: URL, arguments: [String], environment: [String: String], workingDirectory: URL?
    ) async throws -> ProcessResult {
        await next(arguments)
    }
}

/// Lets a test push file events by hand.
private final class PushedEvents: FileSystemEventSource, @unchecked Sendable {
    private var continuations: [AsyncStream<FileSystemEvent>.Continuation] = []
    private(set) var watched: [URL] = []
    func events(for url: URL) -> AsyncStream<FileSystemEvent> {
        watched.append(url)
        return AsyncStream { continuation in self.continuations.append(continuation) }
    }
    func emit(_ url: URL) {
        continuations.forEach { $0.yield(FileSystemEvent(url: url, kind: .created)) }
    }
}

private let vault = URL(fileURLWithPath: "/tmp/lab-service-vault")
private let prefix = ["--vault", "/tmp/lab-service-vault"]
private let emptyList = Data(#"{"schema_version":1,"threads":[],"needs_you":{"proposals":0,"close_proposals":0}}"#.utf8)

@MainActor
private func makeService(
    runner: any ProcessRunner,
    engine: URL? = URL(fileURLWithPath: "/usr/bin/scoutctl"),
    events: any FileSystemEventSource = PushedEvents()
) -> LabService {
    LabService(scoutctl: { engine }, argumentsPrefix: prefix, runner: runner, vault: vault, fileEvents: events)
}

@MainActor
private func waitUntil(_ condition: () async -> Bool) async -> Bool {
    for _ in 0..<100 {
        if await condition() { return true }
        try? await Task.sleep(nanoseconds: 50_000_000)
    }
    return false
}

@MainActor
@Suite("LabService")
struct LabServiceTests {
    @Test func refreshDecodesTheList() async throws {
        let runner = StubLabRunner([ok(try fixture("lab-list"))])
        let service = makeService(runner: runner)
        #expect(service.availability == .loading)
        #expect(service.revision == 0)
        await service.refresh()
        #expect(service.availability == .ready)
        let expected = try LabDecode.list(fixture("lab-list"))
        #expect(service.list?.threads.count == expected.threads.count)
        #expect(service.list == expected)
        #expect(service.revision == 1)
        #expect(await runner.recorded() == [prefix + ["lab", "list", "--json"]])
    }

    @Test func revisionOnlyRisesWhenTheListChanges() async throws {
        let runner = StubLabRunner([ok(try fixture("lab-list")), ok(try fixture("lab-list")), ok(emptyList)])
        let service = makeService(runner: runner)
        await service.refresh()
        await service.refresh()
        #expect(service.revision == 1)
        await service.refresh()
        #expect(service.revision == 2)
    }

    @Test func oldEngineIsEngineTooOld() async {
        let stderr = "Usage: scoutctl [OPTIONS] COMMAND [ARGS]...\nError: No such command 'lab'."
        let service = makeService(runner: StubLabRunner([failed(2, stderr)]))
        await service.refresh()
        #expect(service.availability == .engineTooOld)
        #expect(service.list == nil)
    }

    @Test func gatedEngineIsUnavailable() async {
        let runner = StubLabRunner([ok(emptyList)])
        let service = makeService(runner: runner, engine: nil)
        await service.refresh()
        #expect(service.availability == .engineUnavailable)
        #expect(await runner.recorded().isEmpty)
        await #expect(throws: LabServiceError.engineUnavailable) { try await service.thread("a") }
        #expect(await runner.recorded().isEmpty)
    }

    @Test func anEngineThatCantBeStartedSaysSoPlainly() async {
        let service = makeService(runner: LabLaunchFailingRunner())
        await service.refresh()
        #expect(service.availability == .failed(EngineLaunchFailure.message))
        await #expect(throws: LabServiceError.failed(EngineLaunchFailure.message)) { try await service.thread("a") }
    }

    @Test func aFailureKeepsTheLastList() async throws {
        let runner = StubLabRunner([ok(try fixture("lab-list")), failed(1, "Traceback\nError: lab lock busy\n")])
        let service = makeService(runner: runner)
        await service.refresh()
        let before = service.list
        #expect(before != nil)
        await service.refresh()
        #expect(service.list == before)
        #expect(service.availability == .failed("Error: lab lock busy"))
    }

    @Test func anUnsupportedSchemaFailsAndKeepsTheLastList() async throws {
        let future = Data(#"{"schema_version":2,"threads":[],"needs_you":{"proposals":0,"close_proposals":0}}"#.utf8)
        let runner = StubLabRunner([ok(try fixture("lab-list")), ok(future)])
        let service = makeService(runner: runner)
        await service.refresh()
        let before = service.list
        await service.refresh()
        #expect(service.list == before)
        if case .failed = service.availability {} else { Issue.record("expected .failed, got \(service.availability)") }
    }

    @Test func noLabFolderIsAnEmptyReadyList() async {
        let service = makeService(runner: StubLabRunner([ok(emptyList)]))
        await service.refresh()
        #expect(service.availability == .ready)
        #expect(service.list?.threads.isEmpty == true)
    }

    @Test func aLabFolderAppearingTriggersARefresh() async throws {
        let runner = StubLabRunner([ok(emptyList), ok(try fixture("lab-list"))])
        let events = PushedEvents()
        let service = makeService(runner: runner, events: events)
        service.start()
        #expect(events.watched == [vault.appendingPathComponent("knowledge-base")])
        #expect(await waitUntil { await runner.recorded().count == 1 })

        // An unrelated note changing is not the lab's business.
        events.emit(vault.appendingPathComponent("knowledge-base/people/alex.md"))
        try await Task.sleep(nanoseconds: 600_000_000)
        #expect(await runner.recorded().count == 1)

        // The folder itself appearing is.
        events.emit(vault.appendingPathComponent("knowledge-base/lab"))
        #expect(await waitUntil { await runner.recorded().count == 2 })
        events.emit(vault.appendingPathComponent("knowledge-base/lab/lab.md"))
        #expect(await waitUntil { await runner.recorded().count == 3 })
        #expect(service.list?.threads.count == 1)
    }

    /// FSEvents reports real paths: a vault reached through a symlink still refreshes.
    @Test func aSymlinkedVaultRefreshesOnRealPathEvents() async throws {
        let fm = FileManager.default
        let base = fm.temporaryDirectory.appendingPathComponent("lab-symlink-\(UUID().uuidString)", isDirectory: true)
        defer { try? fm.removeItem(at: base) }
        let real = base.appendingPathComponent("real-vault", isDirectory: true)
        let lab = real.appendingPathComponent("knowledge-base/lab/summary-drift", isDirectory: true)
        try fm.createDirectory(at: lab, withIntermediateDirectories: true)
        let front = lab.appendingPathComponent("summary-drift.md")
        try Data("# t\n".utf8).write(to: front)
        let link = base.appendingPathComponent("linked-vault")
        try fm.createSymbolicLink(at: link, withDestinationURL: real)

        let runner = StubLabRunner([ok(emptyList), ok(try fixture("lab-list"))])
        let events = PushedEvents()
        let service = LabService(scoutctl: { URL(fileURLWithPath: "/usr/bin/scoutctl") }, argumentsPrefix: prefix,
                                 runner: runner, vault: link, fileEvents: events)
        service.start()
        #expect(await waitUntil { await runner.recorded().count == 1 })

        // The event names the real file, as FSEvents does (with the `/private` form macOS
        // reports for a temp folder), never the symlink.
        events.emit(URL(fileURLWithPath: "/private" + front.resolvingSymlinksInPath().path))
        #expect(await waitUntil { await runner.recorded().count == 2 })
        #expect(service.list?.threads.count == 1)
    }

    /// An experiment's own folder (checkpoints, logs, outputs) doesn't change the list;
    /// its note, the front page, the timeline and `lab.md` do.
    @Test func experimentOutputDoesNotRereadTheList() {
        let lab = "/v/knowledge-base/lab"
        func changes(_ rel: String) -> Bool {
            LabService.changesList(URL(fileURLWithPath: "/v/knowledge-base/" + rel), lab: lab)
        }
        #expect(changes("lab"))
        #expect(changes("lab/lab.md"))
        #expect(changes("lab/summary-drift"))
        #expect(changes("lab/summary-drift/summary-drift.md"))
        #expect(changes("lab/summary-drift/timeline/2026-11.md"))
        #expect(changes("lab/summary-drift/experiments"))
        #expect(changes("lab/summary-drift/experiments/summary-drift-E2-section-hash.md"))
        #expect(!changes("lab/summary-drift/experiments/summary-drift-E2-section-hash/run.log"))
        #expect(!changes("lab/summary-drift/experiments/summary-drift-E2-section-hash/checkpoints/step-100.pt"))
        #expect(!changes("people/alex.md"))
        #expect(!changes("lab-notes.md"))
        // A deleted file can't be resolved, so its `/private` form is read like the vault's.
        #expect(LabService.changesList(URL(fileURLWithPath: "/private/var/v/knowledge-base/lab/lab.md"),
                                       lab: "/var/v/knowledge-base/lab"))
    }

    @Test func experimentOutputEventsDoNotRefresh() async throws {
        let runner = StubLabRunner([ok(emptyList)])
        let events = PushedEvents()
        let service = makeService(runner: runner, events: events)
        service.start()
        #expect(await waitUntil { await runner.recorded().count == 1 })
        events.emit(vault.appendingPathComponent("knowledge-base/lab/t/experiments/t-E1-x/checkpoints/a.pt"))
        try await Task.sleep(nanoseconds: 600_000_000)
        #expect(await runner.recorded().count == 1)
        events.emit(vault.appendingPathComponent("knowledge-base/lab/t/experiments/t-E1-x.md"))
        #expect(await waitUntil { await runner.recorded().count == 2 })
    }

    /// An Understanding, Evidence or comment edit leaves the list as it was: the open
    /// thread still hears of it, after the list is re-read, and no other thread does.
    @Test func anEditInAThreadFolderReachesThatThreadEvenWhenTheListIsUnchanged() async throws {
        let runner = StubLabRunner([ok(try fixture("lab-list"))])
        let events = PushedEvents()
        let service = makeService(runner: runner, events: events)
        service.start()
        #expect(await waitUntil { await runner.recorded().count == 1 && service.revision == 1 })
        #expect(service.threadEdit("summary-drift") == 0)

        events.emit(vault.appendingPathComponent("knowledge-base/lab/summary-drift/summary-drift.md"))
        #expect(await waitUntil { service.threadEdit("summary-drift") == 1 })
        #expect(await runner.recorded().count == 2)
        #expect(service.revision == 1)  // the same list: only the thread's own counter moved
        #expect(service.threadEdit("other") == 0)

        events.emit(vault.appendingPathComponent("knowledge-base/lab/summary-drift/summary-drift-timeline.md"))
        #expect(await waitUntil { service.threadEdit("summary-drift") == 2 })

        // An experiment's output folder is not the page's business; lab.md is no thread's.
        events.emit(vault.appendingPathComponent("knowledge-base/lab/summary-drift/experiments/summary-drift-E2-x/run.log"))
        events.emit(vault.appendingPathComponent("knowledge-base/lab/lab.md"))
        #expect(await waitUntil { await runner.recorded().count == 3 })
        try await Task.sleep(nanoseconds: 400_000_000)
        #expect(service.threadEdit("summary-drift") == 2)
    }

    @Test func threadSlugIsTheFolderUnderTheLab() {
        let lab = "/v/knowledge-base/lab"
        func slug(_ rel: String) -> String? {
            LabService.threadSlug(URL(fileURLWithPath: "/v/knowledge-base/" + rel), lab: lab)
        }
        #expect(slug("lab/summary-drift/summary-drift.md") == "summary-drift")
        #expect(slug("lab/summary-drift/experiments/summary-drift-E2-section-hash.md") == "summary-drift")
        #expect(slug("lab/summary-drift") == "summary-drift")
        #expect(slug("lab/lab.md") == nil)
        #expect(slug("lab") == nil)
        #expect(slug("people/alex.md") == nil)
        #expect(LabService.threadSlug(URL(fileURLWithPath: "/private/var/v/knowledge-base/lab/t/t.md"),
                                      lab: "/var/v/knowledge-base/lab") == "t")
    }

    @Test func showMapsAMissingThread() async {
        let service = makeService(runner: StubLabRunner([failed(1, "Error: no lab thread 'gone'")]))
        await #expect(throws: LabServiceError.noSuchThread("gone")) { try await service.thread("gone") }
    }

    @Test func showDecodesAThread() async throws {
        let runner = StubLabRunner([ok(try fixture("lab-thread"))])
        let service = makeService(runner: runner)
        let doc = try await service.thread("anything")
        #expect(doc == (try LabDecode.thread(fixture("lab-thread"))))
        #expect(await runner.recorded() == [prefix + ["lab", "show", "anything", "--json"]])
    }

    /// A thread read once is kept, so reopening it shows that copy at once; the next read
    /// replaces it, a failed read leaves it, and a thread that is gone is forgotten.
    @Test func aReadThreadIsKeptForItsNextOpening() async throws {
        let first = try fixture("lab-thread")
        var changed = try #require(JSONSerialization.jsonObject(with: first) as? [String: Any])
        changed["understanding"] = "Something newer."
        let second = try JSONSerialization.data(withJSONObject: changed)
        let runner = StubLabRunner([ok(first), ok(second), failed(1, "Error: lab lock busy"),
                                    failed(1, "Error: no lab thread 'summary-drift'")])
        let service = makeService(runner: runner)
        #expect(service.cachedThread("summary-drift") == nil)
        #expect(LabThreadRefresh.openingPhase(cached: service.cachedThread("summary-drift")) == .loading)

        let a = try await service.thread("summary-drift")
        #expect(service.cachedThread("summary-drift") == a)
        // Reopened: the kept copy shows at once, before any read.
        #expect(LabThreadRefresh.openingPhase(cached: service.cachedThread("summary-drift")) == .loaded(a))
        #expect(await runner.recorded().count == 1)

        // The read behind it differs: it replaces the copy on screen and the kept one.
        let b = try await service.thread("summary-drift")
        #expect(b != a)
        #expect(b.understanding == "Something newer.")
        #expect(LabThreadRefresh.settle(current: .loaded(a), read: .loaded(b)).phase == .loaded(b))
        #expect(service.cachedThread("summary-drift") == b)

        // A failed read keeps the kept copy.
        await #expect(throws: LabServiceError.self) { try await service.thread("summary-drift") }
        #expect(service.cachedThread("summary-drift") == b)

        // A thread that is gone is forgotten.
        await #expect(throws: LabServiceError.noSuchThread("summary-drift")) { try await service.thread("summary-drift") }
        #expect(service.cachedThread("summary-drift") == nil)
        #expect(service.cachedThread("another") == nil)
    }

    // MARK: - Uses

    private static let oneUse = ["topics/a.md": [LabUse(slug: "newer", title: "Newer")]]
    private static let newerUses = Data(
        #"{"schema_version":1,"notes":{"topics/a.md":[{"slug":"newer","title":"Newer"}]}}"#.utf8)

    @Test func aGoodListReadIsFollowedByUses() async throws {
        let runner = StubLabRunner([ok(try fixture("lab-list"))], uses: [ok(try fixture("lab-uses"))])
        let service = makeService(runner: runner)
        #expect(service.uses == [:])
        await service.refresh()
        let expected = try LabDecode.uses(fixture("lab-uses")).notes
        #expect(await waitUntil { service.uses == expected })
        #expect(await runner.recordedUses() == [prefix + ["lab", "uses", "--json"]])
    }

    @Test func aFailedListReadDoesNotReadUses() async throws {
        let runner = StubLabRunner([failed(1, "Error: lab lock busy")])
        let service = makeService(runner: runner)
        await service.refresh()
        try await Task.sleep(nanoseconds: 200_000_000)
        #expect(await runner.recordedUses().isEmpty)
    }

    @Test func anEngineWithoutUsesLeavesItEmptyAndReady() async throws {
        let runner = StubLabRunner([ok(try fixture("lab-list"))], uses: [ok(try fixture("lab-uses")), noSuchUses])
        let service = makeService(runner: runner)
        await service.refresh()
        #expect(await waitUntil { !service.uses.isEmpty })
        await service.refresh()
        #expect(await waitUntil { service.uses.isEmpty })
        #expect(service.availability == .ready)
    }

    /// Reads run one at a time, so once call `n` is made the answer to `n - 1` has been taken in.
    @Test func aFailedUsesReadKeepsTheLastGoodValue() async throws {
        let future = Data(#"{"schema_version":2,"notes":{}}"#.utf8)
        let runner = StubLabRunner([ok(try fixture("lab-list"))],
                                   uses: [ok(Self.newerUses), failed(1, "Error: lab lock busy"),
                                          ok(Data("not json".utf8)), ok(future), failed(1, "Error: busy")])
        let service = makeService(runner: runner)
        await service.refresh()
        #expect(await waitUntil { service.uses == Self.oneUse })
        for call in 2...5 {
            await service.refresh()
            #expect(await waitUntil { await runner.recordedUses().count == call })
            #expect(service.uses == Self.oneUse)
        }
        #expect(service.availability == .ready)
    }

    /// A slow `lab uses` holds nothing up, and a later one waits for it, so the newer answer
    /// is the one that stays.
    @Test func aSlowUsesReadHoldsNothingUpAndIsNotOvertaken() async throws {
        let runner = HeldUsesRunner(list: ok(try fixture("lab-list")))
        let service = makeService(runner: runner)
        await service.refresh()
        #expect(service.availability == .ready)
        #expect(service.list != nil)
        #expect(await waitUntil { await runner.held() == 1 })
        await service.refresh()
        await service.refresh()
        try await Task.sleep(nanoseconds: 200_000_000)
        #expect(await runner.callCount() == 1)

        await runner.answer(ok(try fixture("lab-uses")))
        #expect(await waitUntil { await runner.held() == 1 })
        await runner.answer(ok(Self.newerUses))
        #expect(await waitUntil { service.uses == Self.oneUse })
        try await Task.sleep(nanoseconds: 200_000_000)
        #expect(await runner.callCount() == 2)
    }

    @Test func failureMapping() {
        #expect(LabService.failure(exitCode: 2, stderr: "Error: No such command 'lab'.") == .engineTooOld)
        #expect(LabService.failure(exitCode: 1, stderr: "Error: no lab thread 'x-y'\n") == .noSuchThread("x-y"))
        #expect(LabService.failure(exitCode: 1, stderr: "a\n\nb  \n\n") == .failed("b"))
        #expect(LabService.failure(exitCode: 3, stderr: "") == .failed("Scout's engine couldn't read the lab (exit 3)."))
        // Exit 2 alone is any usage error.
        #expect(LabService.failure(exitCode: 2, stderr: "Error: bad option") == .failed("Error: bad option"))
    }

    @Test func concurrentRefreshesCoalesce() async throws {
        let runner = GatedLabRunner(ok(try fixture("lab-list")))
        let service = makeService(runner: runner)
        async let a: Void = service.refresh()
        async let b: Void = service.refresh()
        async let c: Void = service.refresh()
        #expect(await waitUntil { await runner.callCount() >= 1 })
        await runner.release()
        #expect(await waitUntil { await runner.callCount() == 2 })
        await runner.release()
        _ = await (a, b, c)
        #expect(await runner.callCount() == 2)
        #expect(await runner.maxConcurrent == 1)
        #expect(service.availability == .ready)
    }
}
