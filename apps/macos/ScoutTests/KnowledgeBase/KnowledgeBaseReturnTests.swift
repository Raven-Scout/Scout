import Combine
import Foundation
import Testing
@testable import Scout

/// Leaving the Knowledge Base page and coming back: the page view is thrown
/// away and rebuilt, and its `onAppear` calls `load()` again. The service
/// keeps what was open, reads nothing when the tree is loaded and watched,
/// still follows the disk, and never throws a running scan away.
@MainActor
@Suite("Knowledge Base: leaving and returning")
struct KnowledgeBaseReturnTests {

    /// A scout root with a `knowledge-base/` folder holding `files`.
    private func makeKB(_ files: [String: String]) throws -> URL {
        let root = FileManager.default.temporaryDirectory
            .appendingPathComponent("kb-return-\(UUID().uuidString)")
            .resolvingSymlinksInPath()
        let kb = root.appendingPathComponent("knowledge-base")
        try FileManager.default.createDirectory(at: kb, withIntermediateDirectories: true)
        for (path, contents) in files {
            let url = kb.appendingPathComponent(path)
            try FileManager.default.createDirectory(
                at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
            try contents.write(to: url, atomically: true, encoding: .utf8)
        }
        return root
    }

    private let notes = [
        "people/alex.md": "# Alex\nWorks on [[the-demo]].\n",
        "projects/the-demo.md": "# The demo\n",
        "session-log/week-one.md": "# Week one\n",
    ]

    private func service(_ root: URL, _ events: any FileSystemEventSource) -> KnowledgeBaseService {
        KnowledgeBaseService(scoutDirectory: root, fileEvents: events, drafts: KBDraftStore())
    }

    // MARK: - What was open

    @Test("the open note and the open folders are still there after leaving and coming back")
    func openNoteAndFoldersSurvive() async throws {
        let root = try makeKB(notes); defer { try? FileManager.default.removeItem(at: root) }
        let events = InjectableFS()
        let svc = service(root, events)
        svc.load()                      // first visit
        await svc.scanSettled()

        svc.open("knowledge-base/people/alex.md")
        svc.expanded.insert("knowledge-base/projects")   // a folder opened by hand
        let open = svc.expanded

        // The page switch: nothing of the view survives; the next one loads again.
        svc.load()
        await svc.scanSettled()
        #expect(svc.selectedPath == "knowledge-base/people/alex.md")
        #expect(svc.expanded == open)
        #expect(open.isSuperset(of: ["knowledge-base/people", "knowledge-base/projects"]))

        // A rescan (a note written meanwhile) doesn't close anything either.
        try "# Priya\n".write(to: root.appendingPathComponent("knowledge-base/people/priya.md"),
                              atomically: true, encoding: .utf8)
        await svc.reparseAndWait()
        #expect(svc.selectedPath == "knowledge-base/people/alex.md")
        #expect(svc.expanded == open)
    }

    @Test("going back to the overview is remembered too")
    func overviewSurvives() async throws {
        let root = try makeKB(notes); defer { try? FileManager.default.removeItem(at: root) }
        let svc = service(root, InjectableFS())
        svc.load()
        await svc.scanSettled()
        svc.open("knowledge-base/session-log/week-one.md")
        svc.selectedPath = nil
        svc.load()
        await svc.scanSettled()
        #expect(svc.selectedPath == nil)
        // The group it opened stays open.
        #expect(svc.expanded.contains(KBTreeGrouping.recordsPath))
    }

    // MARK: - No re-read

    @Test("returning to a tree that is loaded and watched reads nothing")
    func noRescanWhenLoadedAndWatching() async throws {
        let root = try makeKB(notes); defer { try? FileManager.default.removeItem(at: root) }
        let svc = service(root, InjectableFS())
        svc.load()
        await svc.scanSettled()
        #expect(svc.state == .loaded)
        #expect(svc.isWatching)
        #expect(svc.scansStarted == 1)
        let generation = svc.indexGeneration

        for _ in 0..<3 {
            svc.load()
            await svc.scanSettled()
        }
        #expect(svc.scansStarted == 1)
        #expect(svc.indexGeneration == generation)   // tree and index weren't replaced
        #expect(svc.state == .loaded)
    }

    @Test("coming back while the first scan is still running doesn't start another")
    func noSecondScanWhileFirstRuns() async throws {
        let root = try makeKB(notes); defer { try? FileManager.default.removeItem(at: root) }
        let svc = service(root, InjectableFS())
        svc.load()
        svc.load()      // left and came back before the scan landed
        #expect(svc.state == .loading)
        await svc.scanSettled()
        #expect(svc.scansStarted == 1)
        #expect(svc.state == .loaded)
        #expect(svc.tree.flatMap(\.allFiles).count == 3)
    }

    @Test("a change on disk after a return still reaches the tree")
    func heldTreeStillFollowsTheDisk() async throws {
        let root = try makeKB(notes); defer { try? FileManager.default.removeItem(at: root) }
        let events = InjectableFS()
        let svc = service(root, events)
        svc.load()
        await svc.scanSettled()
        svc.load()      // the return: no scan, the same watcher
        await svc.scanSettled()
        #expect(svc.tree.flatMap(\.allFiles).count == 3)

        let added = root.appendingPathComponent("knowledge-base/people/sam.md")
        try "# Sam\n".write(to: added, atomically: true, encoding: .utf8)
        events.emit(FileSystemEvent(url: added, kind: .created))

        await waitUntil("the note written after the return should show in the tree") {
            svc.tree.flatMap(\.allFiles).contains { $0.displayName == "sam" }
        }
        #expect(svc.scansStarted == 2)
    }

    @Test("with no watcher running, a return scans again")
    func rescanWhenNotWatching() async throws {
        let root = try makeKB(notes); defer { try? FileManager.default.removeItem(at: root) }
        // A source whose stream ends at once: it can't watch the folder.
        let svc = service(root, NoopFS())
        svc.load()
        await svc.scanSettled()
        await waitUntil("the ended stream should be noticed") { !svc.isWatching }

        try "# Sam\n".write(to: root.appendingPathComponent("knowledge-base/people/sam.md"),
                            atomically: true, encoding: .utf8)
        svc.load()
        await svc.scanSettled()
        #expect(svc.scansStarted == 2)
        #expect(svc.tree.flatMap(\.allFiles).contains { $0.displayName == "sam" })
    }

    @Test("when a visit has to read: the rule")
    func needsScanRule() {
        typealias S = KnowledgeBaseService
        let missing = S.State.missing(URL(fileURLWithPath: "/x"))
        // Loaded and watched: nothing to do.
        #expect(!S.needsScanOnLoad(state: .loaded, isWatching: true, scanInFlight: false))
        #expect(!S.needsScanOnLoad(state: .loaded, isWatching: true, scanInFlight: true))
        // The first scan is on its way.
        #expect(!S.needsScanOnLoad(state: .loading, isWatching: true, scanInFlight: true))
        // Never loaded.
        #expect(S.needsScanOnLoad(state: .idle, isWatching: false, scanInFlight: false))
        #expect(S.needsScanOnLoad(state: .idle, isWatching: true, scanInFlight: false))
        // Nothing watching: changes may have been missed.
        #expect(S.needsScanOnLoad(state: .loaded, isWatching: false, scanInFlight: false))
        #expect(S.needsScanOnLoad(state: .loading, isWatching: false, scanInFlight: true))
        // A folder that was missing or unreadable is worth another look.
        #expect(S.needsScanOnLoad(state: missing, isWatching: true, scanInFlight: false))
        #expect(S.needsScanOnLoad(state: .failed("no"), isWatching: true, scanInFlight: false))
    }

    // MARK: - A scan in flight is never cancelled

    @Test("requests made while a scan runs share one more scan, and the first one delivers")
    func scanInFlightIsNotCancelled() async throws {
        let root = try makeKB(notes); defer { try? FileManager.default.removeItem(at: root) }
        let svc = service(root, InjectableFS())
        var deliveries = 0
        let watching = svc.$tree.dropFirst().sink { _ in deliveries += 1 }
        defer { watching.cancel() }

        svc.load()
        for _ in 0..<5 { svc.reload() }     // a burst of writes while it runs
        await svc.scanSettled()

        #expect(svc.scansStarted == 2)      // the one running, then one for the whole burst
        #expect(deliveries == 2)            // both landed: none was thrown away
        #expect(svc.state == .loaded)
        #expect(svc.tree.flatMap(\.allFiles).count == 3)
    }

    @Test("waiting on a rescan asked for mid-scan waits for the scan queued behind the running one")
    func reparseAndWaitCoversTheQueuedScan() async throws {
        let root = try makeKB(notes); defer { try? FileManager.default.removeItem(at: root) }
        let svc = service(root, InjectableFS())
        svc.load()                      // the first scan starts
        await svc.reparseAndWait()      // queues a second and waits for both
        #expect(svc.scansStarted == 2)
        #expect(svc.state == .loaded)

        // Nothing is left running: the next request scans at once and sees the disk.
        try "# Priya\n".write(to: root.appendingPathComponent("knowledge-base/people/priya.md"),
                              atomically: true, encoding: .utf8)
        await svc.reparseAndWait()
        #expect(svc.scansStarted == 3)
        #expect(svc.tree.flatMap(\.allFiles).contains { $0.displayName == "priya" })
    }
}
