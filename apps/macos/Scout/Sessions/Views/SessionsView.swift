import AppKit
import SwiftUI

/// The Sessions page: the Claude sessions that need you, then the ones
/// working, then the ones waiting on GitHub. A session in any other state is
/// not here; Claude's own app lists those.
///
/// Master (title, then the list), with a detail pane beside it once a session
/// is picked. Watching runs only while this page is on screen.
struct SessionsView: View {
    @EnvironmentObject var service: SessionIndexService
    @Environment(\.openSettings) private var openSettings

    @State private var selectedID: String?
    /// The page's own width, for `DetailPane.layout`. nil until first laid out.
    @State private var pageWidth: CGFloat?
    /// "Open in Claude" couldn't open Claude.
    @State private var openFailure: LaunchFailure?

    /// The shared master–detail width rule.
    typealias DetailPane = DetailPaneLayout

    var body: some View {
        let now = Date()
        let pane = DetailPane.layout(pageWidth: pageWidth, hasSelection: selected != nil, hidesWhenEmpty: true)
        HStack(spacing: 0) {
            master(now: now)
                .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
            if case .shown(let width, let closable) = pane, let selected, let index = service.index {
                Divider()
                SessionDetailView(session: selected, index: index, now: now,
                                  onSelect: { selectedID = $0 }, onOpenInClaude: openInClaude)
                    .frame(width: width)
                    .overlay(alignment: .topTrailing) {
                        if closable {
                            DetailPaneCloseButton(help: "Close session details") { selectedID = nil }
                        }
                    }
            }
        }
        .onGeometryChange(for: CGFloat.self) { $0.size.width } action: { pageWidth = $0 }
        // A picked session that drops out of the index (archived, deleted) takes the
        // pane with it, rather than leaving it open on nothing (T4 review).
        .onChange(of: selected?.id) { _, id in if id == nil { selectedID = nil } }
        // Esc closes the pane; with nothing selected it steps aside (T4).
        .onExitCommand { if case .shown(_, closable: true) = pane { selectedID = nil } }
        .background(DS.Paper.base)
        .launchFailureAlert("Couldn't open Claude", failure: $openFailure)
        .onAppear {
            service.setAppVisible(NSApp?.occlusionState.contains(.visible) ?? true)
            service.setVisible(true)
        }
        .onDisappear { service.setVisible(false) }
        // Minimised, hidden (Cmd-H), fully covered or on another Space: not
        // being looked at, so stop the 2 s cadence until it is back on screen.
        .onReceive(NotificationCenter.default.publisher(for: NSApplication.didChangeOcclusionStateNotification)) { _ in
            service.setAppVisible(NSApp?.occlusionState.contains(.visible) ?? true)
        }
    }

    /// The picked session, for as long as the list has it. It stays picked
    /// when its state changes, and when it leaves the page's sections for a
    /// state the page doesn't list.
    private var selected: AgentSession? {
        guard let id = selectedID else { return nil }
        return service.index?.sessions.first { $0.id == id }
    }

    private func master(now: Date) -> some View {
        let content = SessionsPageContent.resolve(
            index: service.index,
            hasProblem: service.availability != .ok || service.lastError != nil,
            hasRefreshed: service.hasRefreshed)
        return VStack(alignment: .leading, spacing: 0) {
            SessionsHeader(summary: Self.summary(of: content), service: service)
            Divider().background(DS.Rule.hard)
            banner
            listArea(content, now: now)
                .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
            SessionsPRCheckLine(service: service, now: now)
        }
    }

    static func summary(of content: SessionsPageContent) -> String? {
        if case .sessions(let page) = content { return page.summary }
        return nil
    }

    @ViewBuilder
    private func listArea(_ content: SessionsPageContent, now: Date) -> some View {
        switch content {
        case .reading:
            HStack(spacing: 8) {
                ProgressView().controlSize(.small)
                Text("Reading your Claude sessions…")
                    .font(DS.font(.body))
                    .foregroundStyle(DS.Ink.p3)
            }
            .padding(.horizontal, 24 + SessionRowView.inset)
            .padding(.top, 24)
        case .unavailable:
            // The banner above says what went wrong and what to do.
            Color.clear
        case .nothingLive(let sentence):
            Text(sentence)
                .dsFont(.headline, .serif, weight: .medium)
                .foregroundStyle(DS.Ink.p2)
                .fixedSize(horizontal: false, vertical: true)
                .padding(.horizontal, 24 + SessionRowView.inset)
                .padding(.top, 24)
        case .sessions(let page):
            SessionsSectionsView(page: page, now: now, selectedID: $selectedID, onOpenInClaude: openInClaude)
        }
    }

    /// Brings Claude's desktop app forward (`SessionOpenInClaude`), and says
    /// so when it can't.
    private func openInClaude() {
        Task {
            do {
                try await SessionOpenInClaude.run()
            } catch {
                openFailure = LaunchFailure(error)
            }
        }
    }

    // MARK: Banners

    @ViewBuilder
    private var banner: some View {
        if let problem = Self.problem(availability: service.availability,
                                      lastError: service.lastError,
                                      unreadable: service.index?.unreadableSessions ?? 0,
                                      hasList: service.index != nil) {
            ProblemView(problem: problem, actions: actions(for: problem))
                .padding(.horizontal, 24)
                .padding(.vertical, 8)
        }
    }

    private func actions(for problem: Problem) -> [ProblemAction] {
        switch problem.severity {
        case .info: return []
        default:
            return [.retry { Task { await service.refreshFast() } },
                    // The fix line says Settings ▸ Engine, so land there (R2).
                    ProblemAction("Open Settings") { HelpActions.showEngineSettings(openSettings) }]
        }
    }

    /// What the banner says, in plain words; the engine's own message goes
    /// to Details. `hasList` false means there is nothing on screen to call
    /// out of date: the page couldn't be read at all, and the banner says so.
    static func problem(availability: SessionIndexService.Availability,
                        lastError: String?, unreadable: Int, hasList: Bool = true) -> Problem? {
        switch availability {
        case .engineTooOld:
            return .engineTooOld("Sessions", details: lastError
                ?? "Sessions needs scout-plugin 0.11.0 or later (scoutctl session index). In Claude Code: /scout-update")
        case .engineMissing:
            return .engineUnavailable("Sessions", details: lastError ?? "scoutctl not found")
        case .unsupportedSchema(let version):
            return Problem(
                severity: .warning,
                title: "This version of Scout can't read the newest session list",
                impact: hasList ? "You're seeing the last list it could read." : "There is no list to show until Scout is updated.",
                fix: "Update Scout from Scout ▸ Check for Updates….",
                details: "Session index schema v\(version); this app reads v\(SessionIndex.supportedSchemaVersion).")
        case .ok:
            if let lastError {
                return Problem(
                    severity: .error,
                    title: hasList ? "Couldn't refresh the session list" : "Couldn't read your Claude sessions",
                    impact: hasList ? "The list may be out of date." : "There is no list to show.",
                    fix: "Try again. If it keeps failing, copy the details when asking for help.",
                    details: lastError)
            }
            if unreadable > 0 {
                return Problem(
                    severity: .info,
                    title: "\(unreadable) session\(unreadable == 1 ? "" : "s") couldn't be read and \(unreadable == 1 ? "isn't" : "aren't") shown.")
            }
            return nil
        }
    }
}

/// One quiet line at the foot of the page when Scout couldn't look up pull
/// requests on GitHub, since that can keep a row from showing or leave its
/// status old. Nothing is drawn when the last check went through.
struct SessionsPRCheckLine: View {
    @ObservedObject var service: SessionIndexService
    let now: Date

    @State private var showingDetails = false

    var body: some View {
        let errors = service.prStatus?.errors ?? []
        if !errors.isEmpty {
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                Text(SessionsFormat.prProblemsSummary(count: errors.count))
                    .font(DS.font(.caption))
                    .foregroundStyle(DS.Ink.p3)
                    .fixedSize(horizontal: false, vertical: true)
                Button("Show details") { showingDetails = true }
                    .buttonStyle(.ds(.link, size: .small))
                    .fixedSize()
                    .popover(isPresented: $showingDetails, arrowEdge: .top) {
                        PRCheckProblemsView(
                            errors: errors,
                            finishedAt: service.prStatus?.finishedAt,
                            now: now,
                            onCheckAgain: {
                                showingDetails = false
                                Task { await service.refreshPRs() }
                            })
                    }
            }
            .padding(.horizontal, 24 + SessionRowView.inset)
            .padding(.vertical, 10)
            .frame(maxWidth: .infinity, alignment: .leading)
        }
    }
}
