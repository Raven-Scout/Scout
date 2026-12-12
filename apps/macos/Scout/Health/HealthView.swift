import SwiftUI

/// The Health page: are scheduled runs happening, and is there anything the
/// owner has to do? One sentence says so (`HealthVerdict`), then every
/// run-health finding and engine warning in three groups by who has to act
/// (`HealthGroup`): "Needs you" open, the other two closed behind a count.
/// Each is a card in plain words (`HealthCardView`), with the engine's own
/// behind "Technical details".
/// Then the last two weeks, a row per day (`RunHistory`): like days fold into
/// one stretch, a day nothing got through on always has its own row, and a
/// day's runs open on a click. "Show every run" opens the full, searchable
/// list with the activity calendar and the run detail panel
/// (`HealthEveryRunView`), which used to sit on Today. Connectors and usage
/// close the page, one line each.
struct HealthView: View {
    @EnvironmentObject var ledgerService: RunLedgerService
    @EnvironmentObject var engineHealth: EngineHealthService
    /// Opens Settings at its Engine section, which holds the run protection controls.
    var openSettings: () -> Void = {}
    /// The vault's `.scout-logs/`, for "Show log" on a run.
    var logsDirectory: URL? = nil

    @State private var everythingElseExpanded = false
    @State private var reviewedExpanded = false
    /// The closed groups the owner has opened. "Needs you" is always open.
    @State private var openGroups: Set<HealthGroup> = []
    /// The history rows the owner opened, by their newest day.
    @State private var openDays: Set<Date> = []
    /// "Show every run" is showing, opened on this; nil shows the page.
    @State private var everyRun: HealthEveryRunView.Focus?
    /// The page, built once per change of what it reads (`HealthPageCache`).
    @State private var cache = HealthPageCache()

    var body: some View {
        Group {
            if let focus = everyRun {
                HealthEveryRunView(focus: focus) { everyRun = nil }
            } else {
                page
            }
        }
        // A notification's run opens here, in the run list (`AppState.openRun(id:)`).
        .background(PendingRunOpener { everyRun = HealthEveryRunView.Focus(runID: $0) })
    }

    private var page: some View {
        let data = cache.data(ledger: ledgerService.ledger, doctor: engineHealth.doctor,
                              doctorError: engineHealth.lastError, checked: ledgerService.lastChecked)
        return ScrollView {
            // A plain VStack (#83): a closed day row builds nothing below it.
            VStack(alignment: .leading, spacing: 18) {
                header(data.panel.verdict)
                switch ledgerService.state {
                case .loading:
                    // The header's sentence says the page is still reading.
                    EmptyView()
                case .unsupported(let message):
                    notice(message, buttonTitle: "Open Settings", action: openSettings)
                case .failed(let message):
                    notice(message, buttonTitle: "Try again") { Task { await ledgerService.refresh() } }
                case .loaded:
                    loaded(data)
                }
                // Neither reads the run history, so both show whatever state it is in.
                HealthMachinerySections()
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
    private func loaded(_ data: HealthPageData) -> some View {
        let model = data.panel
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
        historySection(data)
    }

    static let historyTitle = "The last two weeks"
    static let everyRunButton = "Show every run"

    /// A row per day; a day's runs are built only when it is opened.
    private func historySection(_ data: HealthPageData) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            sectionLabel(Self.historyTitle)
            Text(PlainText.codeSpans(data.panel.summary)).font(DS.font(.body)).foregroundStyle(DS.Ink.p3)
            VStack(alignment: .leading, spacing: 0) {
                ForEach(data.history.rows) { row in
                    RunHistoryRowView(row: row, isOpen: isOpen(day: row.id), logsDirectory: logsDirectory) { entry in
                        // The run's own day, inside a stretch too.
                        everyRun = HealthEveryRunView.Focus(day: Calendar.current.startOfDay(for: entry.startedAt),
                                                            log: entry.log)
                    }
                    Rectangle().fill(DS.Rule.soft).frame(height: 0.5)
                }
            }
            HStack(spacing: 12) {
                Button {
                    everyRun = HealthEveryRunView.Focus()
                } label: {
                    Label(Self.everyRunButton, systemImage: "chevron.right")
                }
                .buttonStyle(.ds(.link, size: .small))
                .help("Every run, with search, an activity calendar and each run's details")
                if data.history.truncated {
                    Text("Older runs aren't shown.").font(DS.font(.caption)).foregroundStyle(DS.Ink.p4)
                }
            }
            .padding(.top, 4)
        }
    }

    private func isOpen(day: Date) -> Binding<Bool> {
        Binding(get: { openDays.contains(day) },
                set: { open in
                    if open { openDays.insert(day) } else { openDays.remove(day) }
                })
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

/// One ledger run, under its opened day: when, what, how it ended and why,
/// and anything unusual about its protection. A past run offers no fix: a
/// fix belongs to a current problem, which has its card above.
struct RunLedgerRow: View {
    let line: HealthPanelModel.RunLine
    let logsDirectory: URL?
    /// Opens the run's details in the full run list; nil offers no button.
    var openDetail: (() -> Void)? = nil
    /// Inside a day of the history the day is already named: times only.
    var timeOnly = false
    /// "Show log" found no file: the log was cleaned up since the run.
    @State private var logMissing = false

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
                    Text(timeOnly ? line.finished.formatted(date: .omitted, time: .shortened)
                                  : line.finished.formatted(date: .abbreviated, time: .shortened))
                        .font(DS.font(.label)).foregroundStyle(DS.Ink.p3)
                }
                if let reason = line.reason {
                    Text(PlainText.codeSpans(reason)).font(DS.font(.label)).foregroundStyle(DS.Ink.p2)
                        .fixedSize(horizontal: false, vertical: true)
                }
                if let resets = line.resetsAt {
                    Text(Self.resetsText(resets, finished: line.finished))
                        .font(DS.font(.label)).foregroundStyle(DS.Ink.p3)
                }
                ForEach([line.protection, line.integrity].compactMap { $0 }, id: \.self) { concern in
                    Label { Text(PlainText.codeSpans(concern)) } icon: { Image(systemName: "shield.lefthalf.filled.slash") }
                        .font(DS.font(.label)).foregroundStyle(DS.Status.warn)
                }
                HStack(spacing: 10) {
                    if let length = line.length { meta(length) }
                    if let agent = line.agent { meta(agent) }
                    if let openDetail {
                        Button("Details", action: openDetail)
                            .buttonStyle(.ds(.link, size: .small))
                    }
                    // Whether the file is still there is asked on the click, not on every render.
                    if line.log != nil, logsDirectory != nil {
                        Button("Show log") {
                            if let url = Self.existingLog(line.log, in: logsDirectory) {
                                NSWorkspace.shared.activateFileViewerSelecting([url])
                            } else {
                                logMissing = true
                            }
                        }
                        .buttonStyle(.ds(.link, size: .small))
                    }
                }
                if logMissing {
                    Text(Self.logMissingText).font(DS.font(.caption)).foregroundStyle(DS.Ink.p3)
                }
            }
        }
        .padding(.vertical, 6)
        .accessibilityElement(children: .combine)
    }

    static let logMissingText = "This run's log isn't there any more."

    /// "Usage limit resets at 7:40 PM" the same day as the run; with the day when it is another.
    static func resetsText(_ resets: Date, finished: Date, calendar: Calendar = .current,
                           locale: Locale = .current) -> String {
        let base = Date.FormatStyle(locale: locale, calendar: calendar, timeZone: calendar.timeZone)
        let time = resets.formatted(base.hour().minute())
        if calendar.isDate(resets, inSameDayAs: finished) { return "Usage limit resets at \(time)" }
        return "Usage limit resets \(resets.formatted(base.weekday(.abbreviated).month(.abbreviated).day())) at \(time)"
    }

    /// The run's log under `directory`, if the file is still there.
    nonisolated static func existingLog(_ log: String?, in directory: URL?,
                                        exists: (String) -> Bool = { FileManager.default.fileExists(atPath: $0) }) -> URL? {
        guard let log, let directory else { return nil }
        let url = directory.appendingPathComponent(log)
        return exists(url.path) ? url : nil
    }

    private func meta(_ text: String) -> some View {
        Text(text).font(DS.font(.caption)).foregroundStyle(DS.Ink.p3)
    }

    private var icon: String { Self.icon(line.tone) }
    private var color: Color { Self.color(line.tone) }

    /// The symbol a run's ending is drawn with, here and on Today's Runs card.
    static func icon(_ tone: HealthPanelModel.Tone) -> String {
        switch tone {
        case .ok: return "checkmark.circle"
        case .skipped: return "forward.circle"
        case .warning: return "exclamationmark.shield"
        case .problem: return "exclamationmark.triangle"
        }
    }

    static func color(_ tone: HealthPanelModel.Tone) -> Color {
        switch tone {
        case .ok: return DS.Status.ok
        case .skipped: return DS.Ink.p3
        case .warning: return DS.Status.warn
        case .problem: return DS.Status.err
        }
    }
}
