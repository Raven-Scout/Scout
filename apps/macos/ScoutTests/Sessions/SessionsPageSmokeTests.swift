import AppKit
import SwiftUI
import Testing
@testable import Scout

extension SessionsFixture {
    /// A service that has not read anything yet. Its index file is in a temp
    /// folder and nothing is watched.
    @MainActor
    static func service(answering result: ProcessResult) -> SessionIndexService {
        let vault = FileManager.default.temporaryDirectory.appendingPathComponent("sessions-smoke-\(UUID().uuidString)")
        return SessionIndexService(configuration: .init(
            scoutctl: URL(fileURLWithPath: "/usr/bin/env"),
            argumentsPrefix: [],
            runner: ScriptedSessionsRunner(fast: result),
            fileEvents: NoopFS(),
            indexFile: vault.appendingPathComponent(".scout-cache/sessions-index.json"),
            watchRoots: []
        ))
    }

    /// A service that has already run one fast build answering `result`.
    @MainActor
    static func loadedService(answering result: ProcessResult) async -> SessionIndexService {
        let service = service(answering: result)
        await service.refreshFast()
        return service
    }

    /// The fixture as the engine would print it, with some sessions' fields
    /// replaced.
    static func data(patching patches: [String: [String: Any]]) throws -> Data {
        var object = try object()
        var all = object["sessions"] as? [[String: Any]] ?? []
        for i in all.indices {
            guard let id = all[i]["id"] as? String, let patch = patches[id] else { continue }
            for (key, value) in patch { all[i][key] = value }
        }
        object["sessions"] = all
        return try encode(object)
    }
}

/// Renders the page, its list, rows, header and detail pane against the
/// fixture (pattern: ViewSmokeTests). Every body and branch must evaluate and
/// lay out. `.onAppear` does not run under `ViewHost`, so no watch or process
/// starts, and no button is pressed, so nothing is opened.
@MainActor
@Suite("View smoke — sessions page", .serialized)
struct SessionsPageSmokeTests {
    private let now = SessionsFixture.now
    private let home = "/Users/alex"
    private let parked: [String: Any] = ["state": "parked"]
    private let running: [String: Any] = ["state": "running", "last_activity_at": "2026-09-15T11:59:50Z"]

    /// Pages that between them hold every kind of row: all three sections,
    /// helpers folded under a starter, a started-by line, a terminal-only
    /// session that needs you, an out-of-date pull request, and a list whose
    /// "Needs you" section is empty.
    private func pages() throws -> [SessionsPage] {
        var oldPR = try #require(try SessionsFixture.rawSession("local_A")["pr"] as? [String: Any])
        oldPR["stale"] = true
        let needs: [String: Any] = ["state": "needs_you"]
        let variants: [[String: [String: Any]]] = [
            [:],
            ["local_C": running, "local_U": running],
            ["local_C": needs, "cli:aaaaaaaa-0000-0000-0000-000000000007": needs, "local_A": ["pr": oldPR]],
            ["local_A": parked],
        ]
        return try variants.map { SessionsPage(index: try SessionsFixture.index(patching: $0), home: home) }
    }

    // MARK: The page

    @Test("the page renders with sessions and in every banner state")
    func pageRendersInEveryState() async throws {
        var object = try SessionsFixture.object()
        object["schema_version"] = 2
        let schemaTwo = try SessionsFixture.encode(object)
        for result in [
            ProcessResult.ok(try SessionsFixture.data()),
            .failed(2, stderr: "Error: No such command 'index'."),
            .failed(127, stderr: "env: scoutctl: No such file or directory"),
            .failed(1, stderr: "boom"),
            .ok(schemaTwo),
        ] {
            let service = await SessionsFixture.loadedService(answering: result)
            ViewHost.render(SessionsView().environmentObject(service))
        }
    }

    @Test("before the list is read the page is reading, not empty")
    func pageRendersWhileReading() throws {
        let service = SessionsFixture.service(answering: .ok(try SessionsFixture.data()))
        #expect(service.index == nil && !service.hasRefreshed)
        #expect(SessionsPageContent.resolve(index: service.index, hasProblem: false,
                                            hasRefreshed: service.hasRefreshed) == .reading)
        ViewHost.render(SessionsView().environmentObject(service))
    }

    @Test("with nothing live the page is one sentence")
    func pageRendersWithNothingLive() async throws {
        let idle = try SessionsFixture.data(patching: ["local_A": parked, "local_R": parked, "local_W": parked])
        let service = await SessionsFixture.loadedService(answering: .ok(idle))
        #expect(service.hasRefreshed)
        #expect(SessionsPageContent.resolve(index: service.index, hasProblem: false, hasRefreshed: service.hasRefreshed)
                == .nothingLive(SessionsPageContent.nothingLiveNow))
        ViewHost.render(SessionsView().environmentObject(service))
    }

    @Test("a read that fails with no list on screen says so and claims nothing else")
    func pageRendersWhenTheFirstReadFails() async throws {
        let service = await SessionsFixture.loadedService(answering: .failed(1, stderr: "boom"))
        #expect(service.index == nil && !service.hasRefreshed)
        #expect(SessionsPageContent.resolve(index: service.index, hasProblem: service.lastError != nil,
                                            hasRefreshed: service.hasRefreshed) == .unavailable)
        let banner = try #require(SessionsView.problem(availability: service.availability, lastError: service.lastError,
                                                       unreadable: 0, hasList: service.index != nil))
        #expect(banner.title == "Couldn't read your Claude sessions")
        ViewHost.render(SessionsView().environmentObject(service))
    }

    // MARK: The list and its rows

    @Test("the list renders every kind of row, selected or not, at every window width")
    func listRenders() throws {
        for page in try pages() {
            for window in LayoutSize.windowWidths {
                for selected in [nil, "local_A"] {
                    ViewHost.render(
                        SessionsSectionsView(page: page, now: now, selectedID: .constant(selected), onOpenInClaude: {}),
                        size: CGSize(width: LayoutSize.pageWidth(window: window), height: 900))
                }
            }
        }
    }

    @Test("a row fits the list beside an open detail pane at every window width")
    func rowsFitTheList() throws {
        let rows = try pages().flatMap { page in SessionsSection.allCases.flatMap { page.rows(in: $0) } }
        try #require(!rows.isEmpty)
        for window in LayoutSize.windowWidths {
            let page = LayoutSize.pageWidth(window: window)
            guard case .shown(let pane, _) = SessionsView.DetailPane.layout(pageWidth: page, hasSelection: true,
                                                                            hidesWhenEmpty: true)
            else { Issue.record("no pane with a selection at \(window) pt"); continue }
            // The list's own width, then what its padding leaves a row.
            let list = page - pane - 1
            let available = list - 2 * 24
            let stacked = list < SessionRowView.stacksBelow
            for row in rows {
                let view = SessionRowView(row: row, now: now, isSelected: true, stacked: stacked,
                                          onSelect: {}, onOpenInClaude: {})
                let needed = LayoutHarness.minimumWidth(of: view, height: 400)
                #expect(needed <= available, "\(row.id) needs \(needed) pt; a row gets \(available) pt at \(window) pt")
                ViewHost.render(view, size: CGSize(width: available, height: 160))
            }
        }
    }

    // MARK: The header

    @Test("the header renders with and without counts")
    func headerRenders() async throws {
        let service = await SessionsFixture.loadedService(answering: .ok(try SessionsFixture.data()))
        let index = try #require(service.index)
        ViewHost.render(SessionsHeader(summary: SessionsPage(index: index, home: home).summary, service: service),
                        size: CGSize(width: 600, height: 120))
        ViewHost.render(SessionsHeader(summary: nil, service: service), size: CGSize(width: 600, height: 120))
    }

    @Test("the line about unchecked pull requests renders, and so does what it opens")
    func prCheckLineRenders() async throws {
        var object = try SessionsFixture.object()
        object["source_errors"] = [
            ["source": "gh", "message": "pr view failed: example-org/example-repo#98"],
            ["source": "gh", "message": "pr view failed: example-org/example-repo#102"],
        ]
        let service = await SessionsFixture.loadedService(answering: .ok(try SessionsFixture.encode(object)))
        // Nothing to say until a check has failed.
        ViewHost.render(SessionsPRCheckLine(service: service, now: now), size: CGSize(width: 600, height: 60))
        await service.refreshPRs()
        let errors = try #require(service.prStatus?.errors)
        #expect(errors.count == 2)
        ViewHost.render(SessionsPRCheckLine(service: service, now: now), size: CGSize(width: 600, height: 60))
        ViewHost.render(SessionsView().environmentObject(service))
        ViewHost.render(PRCheckProblemsView(errors: errors, finishedAt: now, now: now, onCheckAgain: {}),
                        size: CGSize(width: 380, height: 360))
    }

    // MARK: The detail pane

    @Test("every fixture session renders in the detail pane")
    func detailRendersForEverySession() throws {
        let index = try SessionsFixture.index()
        for session in index.sessions {
            ViewHost.render(SessionDetailView(session: session, index: index, now: now,
                                              onSelect: { _ in }, onOpenInClaude: {}),
                            size: CGSize(width: 380, height: 900))
        }
    }

    @Test("the detail pane fits both of its widths")
    func detailFitsThePane() throws {
        let index = try SessionsFixture.index()
        for session in index.sessions {
            let view = SessionDetailView(session: session, index: index, now: now,
                                         onSelect: { _ in }, onOpenInClaude: {})
            for width in [DetailPaneLayout.regularWidth, 340] {
                ViewHost.render(view, size: CGSize(width: width, height: 900))
            }
        }
    }

    @Test("the terminal button and the state dot render")
    func piecesRender() throws {
        let index = try SessionsFixture.index()
        for id in ["local_A", "local_U", "cli:aaaaaaaa-0000-0000-0000-000000000007"] {
            let session = try #require(SessionsFixture.session(id, in: index))
            for role in [DS.ButtonRole.primary, .secondary] {
                ViewHost.render(SessionResumeButton(session: session, role: role), size: CGSize(width: 240, height: 60))
            }
        }
        #expect(SessionResumeButton.title == "Resume in a terminal")
        for state in AgentSessionState.allCases {
            ViewHost.render(SessionStateDot(state: state, isOpen: state == .parked), size: CGSize(width: 20, height: 20))
        }
    }
}
