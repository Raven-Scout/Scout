import AppKit
import SwiftUI

/// What "Technical details" holds on a Health card: the engine's own sentence, its fix (commands,
/// paths, settings), a failed run's error line, the files a warning is about, how much the engine
/// says it matters, and the id it files the card under. One part per finding or warning the card
/// stands for. Pure, so it is tested without a view.
nonisolated struct HealthCardDetails: Equatable, Sendable {
    nonisolated struct Part: Equatable, Sendable, Identifiable {
        let id: String
        /// The engine's sentence (for a group of files, the app's short form of it).
        let summary: String
        var fix: String? = nil
        /// A failed run's own error line.
        var detail: String? = nil
        /// "High risk: it could send what it reads."
        var risk: String? = nil
        var files: [String] = []
        /// The run's log as the engine wrote it (absolute, or relative to the Scout folder).
        var log: String? = nil
        /// The id the engine files this under.
        var engineID: String? = nil
        /// The run-health finding a Claude session can look into; nil for an engine warning.
        var findingID: String? = nil
        /// What marking it reviewed (or showing it again) takes; nil when it can't be reviewed.
        var review: HealthSummary.Review? = nil
        var reviewedAt: Date? = nil
    }

    let parts: [Part]

    init(card: HealthPanelModel.Card) {
        parts = card.parts.compactMap(Self.part)
    }

    static func part(_ card: HealthPanelModel.Card) -> Part? {
        switch card {
        case .finding(let finding):
            return Part(id: card.id, summary: finding.summary, fix: finding.fix.isEmpty ? nil : finding.fix,
                        detail: finding.detail, log: finding.log, engineID: finding.id, findingID: finding.id)
        case .issue(let issue, let kind):
            // The kinds the app names itself (`doctor.…`) aren't the engine's ids.
            let engineID = issue.review?.id ?? kind.flatMap { $0.hasPrefix("doctor.") ? nil : $0 }
            return Part(id: card.id, summary: issue.title, fix: issue.fix, detail: issue.detail, risk: riskLine(issue),
                        files: issue.items, log: issue.log, engineID: engineID, review: issue.review,
                        reviewedAt: issue.reviewedAt)
        case .merged:
            return nil   // a merged card's parts are findings and warnings, never merged cards
        }
    }

    /// "High risk: it could send what it reads." The engine's risk in words, with its reason.
    static func riskLine(_ issue: HealthSummary.Issue) -> String? {
        guard let risk = issue.risk else { return nil }
        guard let why = issue.riskReason, !why.isEmpty else { return "\(risk.title)." }
        return "\(risk.title): \(why)."
    }

    /// The first finding a Claude session can look into.
    var findingID: String? { parts.lazy.compactMap(\.findingID).first }

    /// The one warning the card can be marked reviewed by; nil for a card that stands for several
    /// (each is marked inside the details) or for none.
    var review: HealthSummary.Review? { parts.count == 1 ? parts[0].review : nil }

    var reviewedAt: Date? { parts.count == 1 ? parts[0].reviewedAt : nil }

    /// Everything, as text, for "Copy details": the card's own words first, so whoever it is
    /// pasted to sees what the owner saw.
    func copyText(words: HealthCardWords) -> String {
        let blocks = parts.map { part in
            [part.summary,
             part.risk,
             part.fix.map { "Scout's own fix: \($0)" },
             part.detail,
             part.files.isEmpty ? nil : "Files:\n" + part.files.joined(separator: "\n"),
             part.log.map { "Log: \($0)" },
             part.engineID.map { "Check: \($0)" }]
                .compactMap { $0 }.joined(separator: "\n")
        }
        return ([[words.title, words.line].compactMap { $0 }.joined(separator: "\n")] + blocks).joined(separator: "\n\n")
    }

    /// A log on disk: relative to the Scout folder from the run ledger, absolute from older
    /// engines' doctor output. nil when it can't be placed inside the folder or isn't there.
    static func logURL(_ log: String?, vault: URL?) -> URL? {
        guard let log, !log.isEmpty else { return nil }
        let url: URL
        if log.hasPrefix("/") {
            url = URL(fileURLWithPath: log)
        } else {
            guard let vault, !log.split(separator: "/").contains("..") else { return nil }
            url = vault.appendingPathComponent(log)
        }
        return FileManager.default.fileExists(atPath: url.path) ? url : nil
    }
}

/// What the Health page's buttons do outside the card: the app's own screens a Health item's fix
/// opens (spec §4.6.1). A nil handler hides its button.
struct HealthCardHandlers {
    /// The review sheet for one agent's suggestions.
    var reviewInbox: ((String) -> Void)? = nil
    /// Updates the engine the app manages; nil when the app doesn't manage it.
    var runEngineUpgrade: (() -> Void)? = nil
    /// Repairs the engine the app manages; nil when the app doesn't manage it.
    var repairEngine: (() -> Void)? = nil
    /// The schedule editor, open on one schedule.
    var editSchedule: ((String) -> Void)? = nil
    /// Settings, at one card's anchor (`SettingsAnchor`).
    var openSettingsAt: ((String) -> Void)? = nil
    /// Settings ▸ Agent copies' "Sync now" for one agent.
    var syncDelegate: ((String) async -> Void)? = nil

    /// Whether the app manages the engine, so it can update and repair it itself.
    var appManagedEngine: Bool { runEngineUpgrade != nil }
}

/// One card on the Health page. Closed, it shows only what a person reads without decoding: what
/// is wrong or waiting, at most one line on what to do, and one button where the app can do
/// something about it. The engine's own words, commands, paths, ids and risk wait behind
/// "Technical details", with "Copy details" and the lesser actions.
struct HealthCardView: View {
    let card: HealthPanelModel.Card
    var group: HealthGroup = .waiting
    /// The Scout folder: the run ledger gives a finding's log relative to it.
    var vaultDirectory: URL? = nil
    /// The ledger rows, which say which sign-in fixes a streak of failures and what stopped recent runs.
    var runs: [RunLedgerEntry] = []
    var openSettings: () -> Void = {}
    /// Reads the run history and the engine's own check again; nil where that isn't offered.
    var checkAgain: (() async -> Void)? = nil
    /// Marks a warning reviewed (`true`) or shows it again; nil where reviewing isn't offered.
    /// Returns what went wrong, or nil.
    var setReviewed: ((HealthSummary.Review, Bool) async -> String?)? = nil
    var handlers = HealthCardHandlers()

    @Environment(\.signInToClaude) private var signInToClaude
    @Environment(\.claudeSignInMode) private var mode
    @Environment(\.useClaudeLogin) private var useClaudeLogin
    @Environment(\.resolvePromptService) private var resolveService

    @State private var showDetails = false
    @State private var copied = false
    @State private var checking = false
    @State private var syncing = false
    @State private var saving = false
    /// Marking reviewed didn't work.
    @State private var failure: String?
    /// A Claude session couldn't be started.
    @State private var launchError: String?

    static let detailsTitle = "Technical details"
    static let fixTitle = "Fix with Claude"
    static let investigateTitle = "Investigate with Claude"

    var body: some View {
        let words = HealthPlainWords.words(for: card, context: .init(runs: runs, mode: mode, group: group,
                                                                          appManagedEngine: handlers.appManagedEngine))
        let details = HealthCardDetails(card: card)
        return VStack(alignment: .leading, spacing: 4) {
            Text(words.title)
                .font(DS.font(.body, weight: .medium))
                .foregroundStyle(DS.Ink.p1)
                .fixedSize(horizontal: false, vertical: true)
            if let line = words.line {
                Text(line)
                    .font(DS.font(.label))
                    .foregroundStyle(DS.Ink.p2)
                    .fixedSize(horizontal: false, vertical: true)
            }
            controls(words, details)
            ForEach([failure, launchError].compactMap { $0 }, id: \.self) { message in
                Label { Text(PlainText.codeSpans(message)) } icon: { Image(systemName: "exclamationmark.triangle.fill") }
                    .font(DS.font(.caption)).foregroundStyle(DS.Status.warn)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if showDetails {
                technical(words, details)
            }
        }
        .padding(12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(RoundedRectangle(cornerRadius: 8).fill(DS.Paper.sunk))
        .overlay(alignment: .leading) {
            RoundedRectangle(cornerRadius: 1.5).fill(stripe(details)).frame(width: 3).accessibilityHidden(true)
        }
        .accessibilityElement(children: .contain)
        .accessibilityLabel(words.title)
    }

    /// Red for something broken until the owner acts, amber for what waits for them or has a quick
    /// fix, grey for what needs nothing and for what they have already reviewed.
    private func stripe(_ details: HealthCardDetails) -> Color {
        if details.reviewedAt != nil { return DS.Ink.p4 }
        switch group {
        case .broken: return DS.Status.err
        case .waiting, .fix: return DS.Status.warn
        case .guarded, .fyi: return DS.Ink.p4
        }
    }

    // MARK: The closed card's buttons

    private func controls(_ words: HealthCardWords, _ details: HealthCardDetails) -> some View {
        HStack(spacing: 10) {
            primary(words.action)
            if let review = details.review, let setReviewed {
                if let at = details.reviewedAt {
                    Text("Reviewed \(at.formatted(date: .abbreviated, time: .shortened))")
                        .font(DS.font(.caption)).foregroundStyle(DS.Ink.p3)
                }
                reviewButton(review, reviewed: details.reviewedAt != nil, setReviewed)
            }
            Button(showDetails ? "Hide technical details" : Self.detailsTitle) { showDetails.toggle() }
                .buttonStyle(.ds(.link, size: .small))
                .accessibilityHint("Shows what Scout's engine reported, in its own words")
        }
        .padding(.top, 2)
    }

    /// The one thing the app can do about the card.
    @ViewBuilder
    private func primary(_ action: HealthCardAction) -> some View {
        switch action {
        case .none:
            EmptyView()
        case .signIn(let flow):
            if let signInToClaude {
                Button(ClaudeSignIn.buttonTitle(flow)) { signInToClaude(flow) }
                    .buttonStyle(.ds(.primary, size: .small))
            }
        case .useClaudeLogin:
            if let useClaudeLogin {
                Button(ClaudeSignIn.signOutTitle) { useClaudeLogin(()) }
                    .buttonStyle(.ds(.primary, size: .small))
            }
        case .openSettings:
            Button("Open Settings", action: openSettings)
                .buttonStyle(.ds(.primary, size: .small))
        case .checkAgain:
            if let checkAgain {
                Button(checking ? "Checking…" : "Check again") {
                    checking = true
                    Task {
                        await checkAgain()
                        checking = false
                    }
                }
                .buttonStyle(.ds(.primary, size: .small))
                .disabled(checking)
            }
        case .openSettingsCard(let target):
            if let open = handlers.openSettingsAt {
                Button(target.buttonTitle) { open(target.anchor) }
                    .buttonStyle(.ds(.primary, size: .small))
            }
        case .fixWithClaude(let findingID):
            if let resolveService {
                HealthClaudeButton(title: Self.fixTitle, subject: .finding(findingID), service: resolveService,
                                   launchError: $launchError)
            }
        case .reviewInbox(let key):
            if let review = handlers.reviewInbox {
                Button(HealthCardAction.reviewInboxTitle) { review(key) }
                    .buttonStyle(.ds(.primary, size: .small))
            }
        case .updateScout:
            if let upgrade = handlers.runEngineUpgrade {
                Button(HealthCardAction.updateScoutTitle, action: upgrade)
                    .buttonStyle(.ds(.primary, size: .small))
            }
        case .updateWithClaude:
            if let folder = vaultDirectory ?? resolveService?.scoutDirectory {
                LaunchClaudeMenu(title: HealthCardAction.updateWithClaudeTitle,
                                 help: "Open Claude with /scout-update, which updates Scout's engine in your Scout folder",
                                 asyncPrompt: { "/scout-update" }, scoutDirectory: folder, launchError: $launchError)
                    .modifier(ButtonChrome())
            }
        case .editSchedule(let slot):
            if let edit = handlers.editSchedule {
                Button(HealthCardAction.editScheduleTitle) { edit(slot) }
                    .buttonStyle(.ds(.primary, size: .small))
            }
        case .repairEngine:
            if let repair = handlers.repairEngine {
                Button(HealthCardAction.repairTitle, action: repair)
                    .buttonStyle(.ds(.primary, size: .small))
            }
        case .syncDelegate(let key):
            if let sync = handlers.syncDelegate {
                Button(syncing ? "Syncing…" : HealthCardAction.syncTitle) {
                    syncing = true
                    Task {
                        await sync(key)
                        syncing = false
                    }
                }
                .buttonStyle(.ds(.primary, size: .small))
                .disabled(syncing)
            }
        }
    }

    private func reviewButton(_ review: HealthSummary.Review, reviewed: Bool,
                              _ setReviewed: @escaping (HealthSummary.Review, Bool) async -> String?) -> some View {
        Button(saving ? "Saving…" : (reviewed ? "Show again" : "Mark reviewed")) {
            saving = true
            failure = nil
            Task {
                failure = await setReviewed(review, !reviewed)
                saving = false
            }
        }
        .buttonStyle(.ds(.secondary, size: .small))
        .disabled(saving)
        .help(reviewed
              ? "Count this again."
              : "Hide this until what it's about changes. Only you can do this; scheduled runs can't.")
    }

    // MARK: Technical details

    private func technical(_ words: HealthCardWords, _ details: HealthCardDetails) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            ForEach(details.parts) { part in
                VStack(alignment: .leading, spacing: 3) {
                    Text(PlainText.codeSpans(part.summary))
                        .font(DS.font(.label)).foregroundStyle(DS.Ink.p2)
                        .fixedSize(horizontal: false, vertical: true)
                        .textSelection(.enabled)
                    if let risk = part.risk {
                        Text(PlainText.codeSpans(risk))
                            .font(DS.font(.caption)).foregroundStyle(DS.Ink.p3)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    if let engineFix = part.fix {
                        Text(PlainText.codeSpans("Scout's own fix: \(engineFix)"))
                            .font(DS.font(.label)).foregroundStyle(DS.Ink.p2)
                            .fixedSize(horizontal: false, vertical: true)
                            .textSelection(.enabled)
                    }
                    if let errorLine = part.detail {
                        Text(errorLine)
                            .font(DS.font(.caption, .mono))
                            .foregroundStyle(DS.Ink.p2)
                            .fixedSize(horizontal: false, vertical: true)
                            .textSelection(.enabled)
                    }
                    if !part.files.isEmpty {
                        IssueFilesDisclosure(files: part.files)
                    }
                    if let engineID = part.engineID {
                        Text("Check: \(engineID)")
                            .font(DS.font(.caption)).foregroundStyle(DS.Ink.p3)
                            .textSelection(.enabled)
                    }
                    // A card that stands for several warnings marks each one here.
                    if details.parts.count > 1, let review = part.review, let setReviewed {
                        reviewButton(review, reviewed: part.reviewedAt != nil, setReviewed)
                            .padding(.top, 2)
                    }
                }
            }
            HStack(spacing: 10) {
                Button(copied ? "Copied" : "Copy details") {
                    ProblemView.copy(details.copyText(words: words))
                    copied = true
                    Task {
                        try? await Task.sleep(for: .seconds(2))
                        copied = false
                    }
                }
                .buttonStyle(.ds(.link, size: .small))
                ForEach(logs(details), id: \.self) { url in
                    Button("Show log") { NSWorkspace.shared.activateFileViewerSelecting([url]) }
                        .buttonStyle(.ds(.link, size: .small))
                }
                // The Claude session, where it isn't already the card's own button.
                if let findingID = details.findingID, let resolveService, !offersClaude(words.action) {
                    HealthClaudeButton(title: Self.investigateTitle, subject: .finding(findingID),
                                       service: resolveService, launchError: $launchError)
                }
            }
        }
        .padding(8)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(RoundedRectangle(cornerRadius: 6).fill(DS.Paper.base))
        .padding(.top, 4)
    }

    private func offersClaude(_ action: HealthCardAction) -> Bool {
        if case .fixWithClaude = action { return true }
        return false
    }

    /// The logs the card's parts name that are on disk, each once.
    private func logs(_ details: HealthCardDetails) -> [URL] {
        var seen: Set<URL> = []
        return details.parts.compactMap { HealthCardDetails.logURL($0.log, vault: vaultDirectory) }
            .filter { seen.insert($0).inserted }
    }
}

/// A Claude session about one run-health finding, under the Health page's own name for it: the
/// engine builds the prompt at click time, exactly as for `ResolveWithClaudeButton`. Shows nothing
/// until the engine says it has the command.
struct HealthClaudeButton: View {
    let title: String
    let subject: ResolveSubject
    let service: ResolvePromptService
    @Binding var launchError: String?

    @State private var supported = false

    var body: some View {
        Group {
            if supported {
                LaunchClaudeMenu(
                    title: title,
                    help: ResolveWithClaudeButton.help,
                    asyncPrompt: { [service, subject] in try await service.prompt(for: subject).prompt },
                    scoutDirectory: service.scoutDirectory,
                    launchError: $launchError
                )
                .modifier(ButtonChrome())
            } else {
                Color.clear.frame(width: 0, height: 0)
            }
        }
        .task(id: subject) { supported = await service.isSupported() }
    }
}

/// A secondary button's fill and outline, for a Claude menu on a card: outlined like the card's
/// other buttons ("Mark reviewed"); bare, it read as text.
private struct ButtonChrome: ViewModifier {
    static let chrome = DS.buttonColors(.secondary, enabled: true)

    func body(content: Content) -> some View {
        content
            .background {
                if let fill = Self.chrome.fill {
                    RoundedRectangle(cornerRadius: DS.buttonCornerRadius).fill(fill.color)  // ds-guard: not a card — a button's chrome
                }
            }
            .overlay {
                if let stroke = Self.chrome.stroke {
                    RoundedRectangle(cornerRadius: DS.buttonCornerRadius).strokeBorder(stroke.color, lineWidth: 0.5)  // ds-guard: not a card — a button's chrome
                }
            }
    }
}
