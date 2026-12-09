import SwiftUI

/// Which change's detail is open.
struct ChangeSelection: Identifiable, Equatable {
    let id: String
}

/// The Changes tab: what Scout changed about itself and whether it helped.
///
/// Top to bottom: the banners, the digest card, what needs the owner's OK, the rules changed without
/// asking (recent ones as rows, older ones as one line), the engagement trend and the change list.
/// Everything is read through
/// `ChangesService`; the owner's decisions go through `ChangesDecisions` and never touch a file.
struct ChangesView: View {
    @EnvironmentObject var service: ChangesService
    @EnvironmentObject var decisions: ChangesDecisions
    /// Where the vault is: the review sheet reads a pending governance file from under it (read-only).
    var vaultDirectory: URL? = nil

    @StateObject private var detailModel = ChangeDetailModel()
    /// The change whose detail is open.
    @State private var opened: ChangeSelection?
    @State private var shownCount = ChangesView.pageSize
    /// The card the arrow keys are on while the list has the keyboard focus.
    @State private var cursorID: String?
    /// The change list's own focus: one Tab stop for every card, the arrow keys move between them.
    @FocusState private var listFocused: Bool
    /// Opens a Knowledge Base note by vault-relative path; set by the main window.
    @Environment(\.openKBNote) private var openKBNote

    static let pageSize = 50
    static let noChangesMessage = "No changes recorded yet."
    static let unsupportedMessage = "Update Scout's engine to see this page."
    static let unverifiedBanner = "Scout couldn't check these changes against git just now, so they're shown unconfirmed and Undo is off."

    var body: some View {
        ScrollViewReader { proxy in
            page
                .onChange(of: cursorID) { _, id in
                    if let id, listFocused { proxy.scrollTo(id) }
                }
        }
    }

    private var page: some View {
        ScrollView {
            // A VStack, not a LazyVStack: the same height-estimation loop as #83.
            VStack(alignment: .leading, spacing: 16) {
                header
                if Self.showsConsentCard(decisions.consent) { ConsentCard(decisions: decisions) }
                content
            }
            .frame(maxWidth: 920, alignment: .leading)
            .padding(.horizontal, 42)
            .padding(.top, 28)
            .padding(.bottom, 64)
            .frame(maxWidth: .infinity, alignment: .center)
        }
        .scrollIndicators(.visible)
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .background(DS.Paper.base)
        .sheet(item: $opened) { selection in
            ChangeDetailView(
                changeID: selection.id, vaultDirectory: vaultDirectory, model: detailModel,
                decisions: decisions, service: service,
                openNote: { openKBNote?($0) },
                openFile: { NSWorkspace.shared.open($0) },
                onClose: { opened = nil })
        }
        .task {
            // AppState reads at launch; this covers a window opened before the engine was ready.
            if case .idle = service.state { await service.refresh() }
            // The owner's out-of-vault answer: read when the tab appears, and again after each refresh.
            _ = await decisions.perform(.consentShow)
        }
        .onChange(of: service.snapshot) { _, _ in
            Task { _ = await decisions.perform(.consentShow) }
        }
    }

    /// The question shows only once the engine has said "not asked"; unread or unreadable shows nothing.
    static func showsConsentCard(_ answer: ConsentAnswer) -> Bool { answer == .notAsked }

    // MARK: - Header

    private var header: some View {
        VStack(alignment: .leading, spacing: 6) {
            Text("Changes")
                .dsFont(.display, .serif, weight: .medium)
                .foregroundStyle(DS.Ink.p1)
            Text("What Scout changed about how it works, and whether each change helped.")
                .font(DS.font(.body))
                .foregroundStyle(DS.Ink.p3)
        }
        .padding(.bottom, 6)
        .overlay(alignment: .bottom) { EditorialRule() }
    }

    // MARK: - Content

    @ViewBuilder
    private var content: some View {
        switch service.state {
        case .idle, .loading:
            ProgressView()
                .frame(maxWidth: .infinity, alignment: .center)
                .padding(.top, 60)
        case .unsupported:
            Text(Self.unsupportedMessage)
                .font(DS.font(.body))
                .foregroundStyle(DS.Ink.p2)
                .padding(.top, 24)
        case .failed(let message):
            VStack(alignment: .leading, spacing: 10) {
                Text(message)
                    .font(DS.font(.body))
                    .foregroundStyle(DS.Status.err)
                    .fixedSize(horizontal: false, vertical: true)
                Button("Retry") { Task { await service.refresh() } }
                    .buttonStyle(.ds(.primary, size: .small))
            }
            .padding(.top, 24)
        case .loaded(let snapshot):
            loaded(snapshot)
        }
    }

    @ViewBuilder
    private func loaded(_ snapshot: ChangesSnapshot) -> some View {
        if let problem = service.refreshProblem {
            DSBanner(tone: .warning, title: Self.refreshBanner(problem))
        }
        ForEach(Self.bannerTitles(for: snapshot.changes), id: \.self) { title in
            DSBanner(tone: .warning, title: title)
        }
        DigestCard(digest: snapshot.digest,
                   testingCount: DigestCard.testingCount(rows: snapshot.changes.changes,
                                                         listed: snapshot.digest.testing.count))
        NeedsOKStrip(items: snapshot.changes.needsOK, vaultDirectory: vaultDirectory,
                     decisions: decisions, service: service)
        // Nil while the history is unverified too: the banner above already says that, so stay quiet then.
        if snapshot.changes.verified || snapshot.changes.governanceBypassed != nil {
            BypassedStrip(items: snapshot.changes.governanceBypassed, now: Date(),
                          canOpen: { ChangeDescription.opens($0, in: snapshot.changes.changes) },
                          onOpen: { open($0, in: snapshot.changes.changes) })
        }
        EngagementTrendView(days: snapshot.engagement.days, changes: snapshot.changes.changes,
                            today: Date(), onSelect: { open($0, in: snapshot.changes.changes) })
        changeList(snapshot)
    }

    // MARK: - The change list

    @ViewBuilder
    private func changeList(_ snapshot: ChangesSnapshot) -> some View {
        let rows = ChangeCard.newestFirst(snapshot.changes.changes)
        VStack(alignment: .leading, spacing: 10) {
            Text("Every change")
                .dsFont(.headline, .serif, weight: .medium)
                .foregroundStyle(DS.Ink.p1)
            if rows.isEmpty {
                Text(Self.noChangesMessage)
                    .font(DS.font(.body))
                    .foregroundStyle(DS.Ink.p3)
            } else {
                let shown = Array(rows.prefix(shownCount))
                let ringed = KeyboardListNavigation.ringed(cursorID, in: shown.map(\.id))
                VStack(alignment: .leading, spacing: 10) {
                    ForEach(shown) { row in
                        // A change with nothing more to say than its card is not a button.
                        ChangeCard(row: row, onOpen: ChangeDescription.hasMoreThanItsRow(row) ? {
                            cursorID = row.id
                            // In the click's own action (see `SchedulesMasterTable.row`).
                            listFocused = true
                            opened = ChangeSelection(id: row.id)
                        } : nil)
                        .dsContainerItem()
                        .dsCursorRing(ringed == row.id, cornerRadius: 8)
                        .id(row.id)
                    }
                }
                // ↑ ↓ Home End step through the cards; Return opens the one the ring is on.
                .dsFocusContainer($listFocused)
                .keyboardListNavigation(
                    when: listFocused,
                    ids: { shown.map(\.id) },
                    selection: $cursorID,
                    announce: { id in shown.first { $0.id == id }.map(ChangeCard.spokenLabel) }
                )
                .onKeyPress(.return) {
                    guard listFocused, let id = KeyboardListNavigation.ringed(cursorID, in: shown.map(\.id)) else {
                        return .ignored
                    }
                    guard ChangeDescription.opens(id, in: shown) else { return .ignored }
                    opened = ChangeSelection(id: id)
                    return .handled
                }
                if rows.count > shownCount {
                    Button("Show older changes") { shownCount += Self.pageSize }
                        .buttonStyle(.ds(.secondary, size: .small))
                }
            }
        }
    }

    /// Opens a change's detail, from the chart or the flagged-edits strip. A change that is no longer in the
    /// list, or has nothing more to say than its card, opens nothing.
    private func open(_ id: String, in rows: [ChangeRow]) {
        guard ChangeDescription.opens(id, in: rows) else { return }
        opened = ChangeSelection(id: id)
    }

    // MARK: - Pure rules

    /// The banner over a snapshot a later refresh couldn't replace.
    static func refreshBanner(_ problem: String) -> String {
        "Couldn't refresh this page: \(problem) Showing what Scout read last."
    }

    /// The banners over a loaded history: only that it couldn't be confirmed.
    static func bannerTitles(for changes: ChangesDocument) -> [String] {
        changes.verified ? [] : [unverifiedBanner]
    }

    /// The sidebar badge: governance changes awaiting your OK plus suspect changes not yet undone.
    /// Counted only from a loaded snapshot; any other state shows no badge.
    static func needsYouCount(_ state: ChangesService.State) -> Int {
        guard case .loaded(let snapshot) = state else { return 0 }
        let awaiting = snapshot.changes.needsOK.filter { $0.state == "awaiting-ok" }.count
        let suspect = snapshot.changes.changes.filter { isSuspectAndNotUndone($0.test) }.count
        return awaiting + suspect
    }

    static func isSuspectAndNotUndone(_ test: ChangeTest) -> Bool {
        test.suspect && test.rolledBackBy == nil
    }
}
