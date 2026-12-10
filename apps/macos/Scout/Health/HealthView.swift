import SwiftUI

/// The Health page: are scheduled runs happening, and is there anything the
/// owner has to do? One sentence says so (`HealthVerdict`), then every
/// run-health finding and engine warning in three groups by who has to act
/// (`HealthGroup`): "Needs you" open, the other two closed behind a count.
/// Each is a card in plain words (`HealthCardView`), with the engine's own
/// behind "Technical details".
/// Then the recent runs from the run ledger in plain words — skips and why,
/// timeouts, runs without write protection, and protected files Scout had to
/// put back. Run protection's settings live in Settings ▸ Engine (card C9).
struct HealthView: View {
    @EnvironmentObject var ledgerService: RunLedgerService
    @EnvironmentObject var engineHealth: EngineHealthService
    /// Opens Settings at its Engine section, which holds the run protection controls.
    var openSettings: () -> Void = {}
    /// The vault's `.scout-logs/`, for "Show log" on a run.
    var logsDirectory: URL? = nil

    @State private var filter: HealthPanelModel.Filter = .all
    @State private var everythingElseExpanded = false
    @State private var reviewedExpanded = false
    /// The closed groups the owner has opened. "Needs you" is always open.
    @State private var openGroups: Set<HealthGroup> = []

    private var model: HealthPanelModel {
        HealthPanelModel(ledger: ledgerService.ledger, doctor: engineHealth.doctor,
                         doctorError: engineHealth.lastError, filter: filter)
    }

    var body: some View {
        // Built once per render: the header and the body read the same one.
        let model = self.model
        return ScrollView {
            // A plain VStack (#83): every row is materialised anyway.
            VStack(alignment: .leading, spacing: 18) {
                header(model.verdict)
                switch ledgerService.state {
                case .loading:
                    // The header's sentence says the page is still reading.
                    EmptyView()
                case .unsupported(let message):
                    notice(message, buttonTitle: "Open Settings", action: openSettings)
                case .failed(let message):
                    notice(message, buttonTitle: "Try again") { Task { await ledgerService.refresh() } }
                case .loaded:
                    loaded(model)
                }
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
        .task { if ledgerService.ledger == nil { await ledgerService.refresh() } }
    }

    // MARK: Header

    private func header(_ verdict: HealthVerdict) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(alignment: .firstTextBaseline, spacing: 14) {
                Text("Health")
                    .dsFont(.display, .serif, weight: .medium)
                    .foregroundStyle(DS.Ink.p1)
                    .accessibilityAddTraits(.isHeader)
                Spacer(minLength: 0)
                if let checked = ledgerService.lastChecked {
                    Text("Checked \(checked.formatted(date: .omitted, time: .shortened))")
                        .font(DS.font(.label))
                        .foregroundStyle(DS.Ink.p3)
                }
                Button("Check now") { Task { await ledgerService.refresh() } }
                    .buttonStyle(.ds(.secondary, size: .small))
            }
            // The engine's notice stands alone when the run history can't be read at all.
            if showsVerdict {
                HStack(alignment: .firstTextBaseline, spacing: 8) {
                    if verdict.level == .loading {
                        ProgressView().controlSize(.small)
                    } else {
                        Circle().fill(color(for: verdict.level)).frame(width: 8, height: 8)
                            .accessibilityHidden(true)
                    }
                    Text(verdict.sentence).font(DS.font(.headline, weight: .medium)).foregroundStyle(DS.Ink.p1)
                        .fixedSize(horizontal: false, vertical: true)
                }
                if let detail = verdict.detail {
                    Text(detail).font(DS.font(.body)).foregroundStyle(DS.Ink.p3)
                }
            }
        }
        .padding(.bottom, 6)
        .overlay(alignment: .bottom) { EditorialRule() }
    }

    // MARK: Loaded

    /// The verdict is drawn while the run history is loading or loaded; a history that can't be read
    /// shows the engine's notice instead.
    private var showsVerdict: Bool {
        switch ledgerService.state {
        case .loading, .loaded: true
        case .unsupported, .failed: false
        }
    }

    @ViewBuilder
    private func loaded(_ model: HealthPanelModel) -> some View {
        // A group with no cards isn't in `cardGroups`, so it isn't drawn; with none at all the
        // sentence above is the whole answer.
        ForEach(model.cardGroups) { group in
            if group.group == .needsYou {
                VStack(alignment: .leading, spacing: 8) {
                    sectionLabel(Self.groupLabel(group))
                    cards(group)
                }
            } else {
                DisclosureGroup(isExpanded: isOpen(group.group)) {
                    VStack(alignment: .leading, spacing: 8) {
                        if let caption = group.group.note {
                            Text(caption).font(DS.font(.label)).foregroundStyle(DS.Ink.p3)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                        cards(group)
                    }
                    .padding(.top, 6)
                } label: {
                    Text(Self.groupLabel(group))
                        .font(DS.font(.body, weight: .medium))
                        .foregroundStyle(DS.Ink.p2)
                }
            }
        }
        if !model.reviewedIssues.isEmpty {
            DisclosureGroup(isExpanded: $reviewedExpanded) {
                VStack(alignment: .leading, spacing: 8) {
                    Text("You looked at these and marked them reviewed. Each comes back on its own if what it's about changes.")
                        .font(DS.font(.label)).foregroundStyle(DS.Ink.p3)
                        .fixedSize(horizontal: false, vertical: true)
                    ForEach(model.reviewedCards) { card in
                        HealthCardView(card: card, group: .upkeep,
                                       vaultDirectory: logsDirectory?.deletingLastPathComponent(),
                                       openSettings: openSettings, setReviewed: setReviewed)
                    }
                }
                .padding(.top, 6)
            } label: {
                Text("Reviewed (\(model.reviewedIssues.count))")
                    .font(DS.font(.body, weight: .medium))
                    .foregroundStyle(DS.Ink.p2)
            }
        }
        if !model.everythingElse.isEmpty {
            DisclosureGroup(isExpanded: $everythingElseExpanded) {
                VStack(alignment: .leading, spacing: 6) {
                    ForEach(Array(model.everythingElse.enumerated()), id: \.offset) { _, note in
                        Text(PlainText.codeSpans(note)).font(DS.font(.label)).foregroundStyle(DS.Ink.p2)
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .textSelection(.enabled)
                    }
                }
                .padding(.top, 6)
            } label: {
                Text("Everything else (\(model.everythingElse.count))")
                    .font(DS.font(.body, weight: .medium))
                    .foregroundStyle(DS.Ink.p2)
            }
        }
        HStack(spacing: 10) {
            Text("Write protection and privacy checks are set in Settings ▸ Engine.")
                .font(DS.font(.label)).foregroundStyle(DS.Ink.p3)
            Button("Open Settings", action: openSettings).buttonStyle(.dsLink)
        }
        runsSection(model)
    }

    private func runsSection(_ model: HealthPanelModel) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack {
                sectionLabel("Recent runs")
                Spacer(minLength: 0)
                Picker("Show", selection: $filter) {
                    ForEach(HealthPanelModel.Filter.allCases) { Text($0.title).tag($0) }
                }
                .pickerStyle(.segmented)
                .fixedSize()
            }
            Text(PlainText.codeSpans(model.summary)).font(DS.font(.body)).foregroundStyle(DS.Ink.p3)
            if model.runs.isEmpty {
                Text(filter == .all ? "No scheduled runs in the last two weeks." : "No runs need attention.")
                    .font(DS.font(.body)).foregroundStyle(DS.Ink.p3)
            }
            ForEach(model.runs) { line in
                RunLedgerRow(line: line, logsDirectory: logsDirectory)
                Rectangle().fill(DS.Rule.soft).frame(height: 0.5)
            }
            if ledgerService.ledger?.truncated == true {
                Text("Older runs aren't shown.").font(DS.font(.caption)).foregroundStyle(DS.Ink.p4)
            }
        }
    }


    private func setReviewed(_ review: HealthSummary.Review, _ reviewed: Bool) async -> String? {
        await engineHealth.setReviewed(review, reviewed: reviewed)
    }

    // MARK: Groups

    /// "Needs you (2)": a group's name and how many cards it holds.
    nonisolated static func groupLabel(_ group: HealthPanelModel.CardGroup) -> String {
        "\(group.group.title) (\(group.cards.count))"
    }

    private func isOpen(_ group: HealthGroup) -> Binding<Bool> {
        Binding(get: { openGroups.contains(group) },
                set: { open in
                    if open { openGroups.insert(group) } else { openGroups.remove(group) }
                })
    }

    private func cards(_ group: HealthPanelModel.CardGroup) -> some View {
        ForEach(group.cards) { card in
            HealthCardView(card: card, group: group.group,
                           vaultDirectory: logsDirectory?.deletingLastPathComponent(),
                           runs: ledgerService.ledger?.runs ?? [],
                           openSettings: openSettings, checkAgain: checkAgain, setReviewed: setReviewed)
        }
    }

    /// A card's "Check again": the run history and the engine's own check, both read anew.
    private func checkAgain() async {
        await ledgerService.refresh()
        await engineHealth.refresh()
    }

    // MARK: Pieces

    private func sectionLabel(_ text: String) -> some View {
        Text(text.uppercased())
            .font(DS.font(.caption, weight: .medium))
            .tracking(0.08 * 11)
            .foregroundStyle(DS.Ink.p3)
            .accessibilityAddTraits(.isHeader)
    }

    private func notice(_ message: String, buttonTitle: String, action: @escaping () -> Void) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 12) {
            Text(message).font(DS.font(.body)).foregroundStyle(DS.Ink.p2)
            Button(buttonTitle, action: action).buttonStyle(.dsLink)
        }
    }

    /// Green when all is well, amber when runs are paused or something waits for the owner, red
    /// only when something is broken until the owner acts.
    private func color(for level: HealthVerdict.Level) -> Color {
        switch level {
        case .ok: return DS.Status.ok
        case .paused, .needsYou: return DS.Status.warn
        case .problem: return DS.Status.err
        case .loading, .unknown: return DS.Ink.p4
        }
    }
}

/// One ledger run: when, what, how it ended and why, and anything unusual
/// about its protection.
struct RunLedgerRow: View {
    let line: HealthPanelModel.RunLine
    let logsDirectory: URL?
    @Environment(\.signInToClaude) private var signInToClaude
    @Environment(\.claudeSignInMode) private var mode

    var body: some View {
        HStack(alignment: .top, spacing: 10) {
            Image(systemName: icon)
                .foregroundStyle(color)
                .frame(width: 16)
                .accessibilityHidden(true)
            VStack(alignment: .leading, spacing: 3) {
                HStack(alignment: .firstTextBaseline, spacing: 8) {
                    Text(line.title).font(DS.font(.body, weight: .medium)).foregroundStyle(DS.Ink.p1)
                    Text(line.outcome).font(DS.font(.body)).foregroundStyle(color == DS.Status.ok ? DS.Ink.p2 : color)
                    Spacer(minLength: 0)
                    Text(line.finished.formatted(date: .abbreviated, time: .shortened))
                        .font(DS.font(.label)).foregroundStyle(DS.Ink.p3)
                }
                if let reason = line.reason {
                    Text(PlainText.codeSpans(reason)).font(DS.font(.label)).foregroundStyle(DS.Ink.p2)
                        .fixedSize(horizontal: false, vertical: true)
                }
                if let fix = line.fix {
                    (Text("What to do: ").fontWeight(.semibold) + Text(PlainText.codeSpans(fix)))
                        .font(DS.font(.label)).foregroundStyle(DS.Ink.p2)
                        .fixedSize(horizontal: false, vertical: true)
                }
                if let resets = line.resetsAt {
                    Text("Usage limit resets \(resets.formatted(date: .abbreviated, time: .shortened))")
                        .font(DS.font(.label)).foregroundStyle(DS.Ink.p3)
                }
                ForEach([line.protection, line.integrity].compactMap { $0 }, id: \.self) { concern in
                    Label { Text(PlainText.codeSpans(concern)) } icon: { Image(systemName: "shield.lefthalf.filled.slash") }
                        .font(DS.font(.label)).foregroundStyle(DS.Status.warn)
                }
                HStack(spacing: 10) {
                    if let flow = ClaudeSignIn.signInFlow(failureClass: line.failureClass, mode: mode),
                       let signInToClaude {
                        Button(ClaudeSignIn.buttonTitle(flow)) { signInToClaude(flow) }
                            .buttonStyle(.ds(.primary, size: .small))
                    }
                    if let length = line.length { meta(length) }
                    if let agent = line.agent { meta(agent) }
                    if let url = logURL {
                        Button("Show log") { NSWorkspace.shared.activateFileViewerSelecting([url]) }
                            .buttonStyle(.ds(.link, size: .small))
                    }
                }
            }
        }
        .padding(.vertical, 6)
        .accessibilityElement(children: .combine)
    }

    private var logURL: URL? {
        guard let log = line.log, let dir = logsDirectory else { return nil }
        let url = dir.appendingPathComponent(log)
        return FileManager.default.fileExists(atPath: url.path) ? url : nil
    }

    private func meta(_ text: String) -> some View {
        Text(text).font(DS.font(.caption)).foregroundStyle(DS.Ink.p3)
    }

    private var icon: String {
        switch line.tone {
        case .ok: return "checkmark.circle"
        case .skipped: return "forward.circle"
        case .warning: return "exclamationmark.shield"
        case .problem: return "exclamationmark.triangle"
        }
    }

    private var color: Color {
        switch line.tone {
        case .ok: return DS.Status.ok
        case .skipped: return DS.Ink.p3
        case .warning: return DS.Status.warn
        case .problem: return DS.Status.err
        }
    }
}
