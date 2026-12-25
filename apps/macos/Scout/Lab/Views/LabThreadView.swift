import SwiftUI

/// Where the thread page is: reading, showing a thread, gone, or failed.
nonisolated enum LabThreadPhase: Equatable, Sendable {
    case loading
    case loaded(LabThreadDocument)
    /// `lab show` says there is no such thread (rejected and cleaned up,
    /// renamed, or deleted while the page was open).
    case gone
    case failed(String)
}

/// One research thread's page, read through `scoutctl lab show` (`LabService.thread`).
///
/// It reads top to bottom as the owner needs it: the title with the question under it;
/// what Scout believes now; what changed (results and timeline as one list); what is still
/// open; experiments, when there are any; sources, five at a time; one place to talk to
/// Scout; and a one-line history at the foot. Pause, close and reopen sit in the ⋯ menu.
///
/// A thread read before opens at once from `LabService`'s kept copy (`initialPhase`), and
/// the read that follows replaces it. It reloads whenever the list changes
/// (`LabService.revision`) or a file in the thread's folder does (`LabService.threadEdit`),
/// so a research run's write shows up while the page is open, and a thread that disappears
/// turns into the gone state rather than a page of stale actions.
struct LabThreadView: View {
    @EnvironmentObject var lab: LabService
    @EnvironmentObject var appState: AppState
    @Environment(\.undoManager) private var undoManager
    /// Opens a note over this page (`LabListView` sets it).
    @Environment(\.openKBNote) private var openKBNote

    let slug: String
    /// Clears the list's selection ("Back to the list" from the gone state).
    var onBack: () -> Void = {}
    /// Runs an owner verb; the String is the EID for an experiment's action.
    /// nil (the app's case) runs it through `LabActions`; tests pass their own.
    var onVerb: ((LabVerb, String?) -> Void)? = nil
    /// False while another page is open over this one: Scout's replies stay unread.
    let isShown: Bool
    /// Whether a source's name is a vault file's and no note's (`LabSourceRow`).
    let isVaultFile: (String) -> Bool

    /// `isShown` as it is now. A load that started before a note opened over the page reads
    /// this when it lands; its own copy of `isShown` would be out of date.
    @State private var shownNow: Bool
    @State private var phase: LabThreadPhase
    @State private var attempt = 0
    @State private var showsClosedQuestions = false
    @State private var showsOlderChanges = false
    /// How many times "Show more" was pressed under Sources, from 1.
    @State private var sourcePages = 1
    /// True while a verb's write runs: the verb buttons show disabled.
    @State private var writing = false
    /// A veto or stop waiting for the owner's yes.
    @State private var confirming: LabOp?
    /// A stop's "the stop is pending: …" line and the list revision it arrived at. It
    /// shows until dismissed or the list next changes (the run stopped, or anything else).
    @State private var stopNote: (text: String, revision: Int)?
    /// Why the last read couldn't refresh the copy on screen (`LabThreadRefresh.settle`).
    @State private var staleNote: String?
    /// The `pageKey` whose load last ran `afterLoad`.
    @State private var refreshedPage: String?

    /// `initialPhase` is the kept copy when there is one (`LabThreadRefresh.openingPhase`);
    /// tests also use it to render a state without running `lab show`.
    init(slug: String, initialPhase: LabThreadPhase = .loading,
         onBack: @escaping () -> Void = {}, onVerb: ((LabVerb, String?) -> Void)? = nil,
         isShown: Bool = true, isVaultFile: @escaping (String) -> Bool = { _ in false }) {
        self.slug = slug
        self.onBack = onBack
        self.onVerb = onVerb
        self.isShown = isShown
        self.isVaultFile = isVaultFile
        _shownNow = State(initialValue: isShown)
        _phase = State(initialValue: initialPhase)
    }

    var body: some View {
        content
            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
            .task(id: Self.loadKey(slug: slug, revision: lab.revision, threadEdit: lab.threadEdit(slug),
                                   attempt: attempt)) { await load() }
            .onChange(of: isShown) { _, shown in
                shownNow = shown
                // Replies that arrived while the page was covered are read now.
                if shown, case .loaded(let doc) = phase {
                    appState.markLabSeen(slug, newest: LabThreadModel.newestReply(doc))
                }
            }
            // The button and message come from the presented op, so the dialog keeps its
            // words while it closes after `confirming` is cleared.
            .confirmationDialog(
                confirming.flatMap(LabActions.confirmation(for:))?.title ?? "",
                isPresented: Binding(get: { confirming != nil }, set: { if !$0 { confirming = nil } }),
                titleVisibility: .visible,
                presenting: confirming
            ) { op in
                Button(LabActions.confirmation(for: op)?.button ?? "", role: .destructive) { run(op) }
                Button("Cancel", role: .cancel) {}
            } message: { op in
                Text(LabActions.confirmation(for: op)?.message ?? "")
            }
    }

    // MARK: - Writing

    private var actions: LabActions {
        LabActions(writer: appState.labWriter, service: lab, undo: appState.vaultUndo,
                   onNote: { [lab] in stopNote = ($0, lab.revision) })
    }

    /// What the verb buttons run: nil while a write is in flight, so they show disabled.
    private var verbHandler: ((LabVerb, String?) -> Void)? {
        if writing { return nil }
        return onVerb ?? { verb, eid in handle(verb, eid: eid) }
    }

    private func handle(_ verb: LabVerb, eid: String?) {
        switch verb {
        case .open:
            guard case .loaded(let doc) = phase,
                  let target = doc.experiments.first(where: { $0.eid == eid })?.target else { return }
            openKBNote?(target)
        default:
            guard let op = LabActions.op(for: verb, slug: slug, eid: eid) else { return }
            if LabActions.confirmation(for: op) != nil {
                confirming = op
            } else {
                run(op)
            }
        }
    }

    private func run(_ op: LabOp) {
        writing = true
        let actions = actions
        Task {
            _ = await actions.perform(op, undoManager: undoManager)
            writing = false
        }
    }

    /// The composer's send for a comment on `target`. It waits for an in-flight write, as
    /// the verb buttons do, and holds the others off while it runs. A send refused here
    /// returns false, so the composer keeps the text.
    private var sendComment: (LabCommentTarget, String) async -> Bool {
        let actions = actions
        return { [slug, undoManager] target, text in
            guard !writing else { return false }
            writing = true
            defer { writing = false }
            return await actions.perform(.comment(slug: slug, on: target, text: text), undoManager: undoManager)
        }
    }

    @ViewBuilder
    private var content: some View {
        switch phase {
        case .loading:
            ProgressView().frame(maxWidth: .infinity).padding(.top, 40)
        case .gone:
            gone
        case .failed(let message):
            DSBanner(tone: .error, accessibilityTitle: LabThreadCopy.failedTitle) {
                DSBannerText(title: LabThreadCopy.failedTitle,
                             actions: [ProblemAction(LabThreadCopy.tryAgain) { phase = .loading; attempt += 1 }])
                LabTechnicalDetails(lines: [message])
            }
            .padding(28)
        case .loaded(let doc):
            ScrollView {
                page(doc)
                    .padding(28)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
            .scrollIndicators(.visible)
        }
    }

    // MARK: - Loading

    private func load() async {
        let key = Self.pageKey(slug: slug, attempt: attempt)
        let next = await Self.read(slug, lab: lab, appState: appState, isShown: { shownNow })
        guard !Task.isCancelled else { return }
        let settled = LabThreadRefresh.settle(current: phase, read: next)
        phase = settled.phase
        staleNote = settled.staleNote
        let isNewPage = refreshedPage != key
        if case .loaded = next { refreshedPage = key }
        await Self.afterLoad(next, isNewPage: isNewPage, lab: lab)
    }

    /// The page a load is for. A reload the list's revision caused keeps the same key.
    nonisolated static func pageKey(slug: String, attempt: Int) -> String { "\(slug)#\(attempt)" }

    /// What reloads the page: the list changing, a file in this thread's folder changing
    /// (an Understanding, Evidence or comment edit the list doesn't show), or Try again.
    nonisolated static func loadKey(slug: String, revision: Int, threadEdit: Int, attempt: Int) -> String {
        "\(slug)#\(revision)#\(threadEdit)#\(attempt)"
    }

    /// `running_detail` lives outside the vault and fires no file event, so a page that just
    /// opened (or was retried) on a thread with a running experiment re-reads the list once,
    /// for a current elapsed time and Stop. Any other thread skips it: the list was read at
    /// launch and is kept current by the file watcher. A reload the list's own change caused
    /// doesn't re-read it, so the two can't drive each other; `refresh` coalesces with a read
    /// already running.
    static func afterLoad(_ phase: LabThreadPhase, isNewPage: Bool, lab: LabService) async {
        guard isNewPage else { return }
        let summary: LabThreadSummary? = {
            guard case .loaded(let doc) = phase else { return nil }
            return lab.list?.threads.first { $0.slug == doc.slug }
        }()
        guard LabThreadRefresh.needsListRefresh(phase, summary: summary) else { return }
        await lab.refresh()
    }

    /// Reads `slug`'s page. Only a page that loaded marks its Scout replies seen:
    /// a gone or failed one leaves the badge alone, and so does one that another page
    /// covers when the read lands (`isShown`).
    static func read(_ slug: String, lab: LabService, appState: AppState,
                     isShown: () -> Bool = { true }) async -> LabThreadPhase {
        do {
            let doc = try await lab.thread(slug)
            if !Task.isCancelled, isShown() {
                appState.markLabSeen(slug, newest: LabThreadModel.newestReply(doc))
            }
            return .loaded(doc)
        } catch {
            return phase(for: error)
        }
    }

    /// What a failed `lab show` leaves the page showing.
    nonisolated static func phase(for error: Error) -> LabThreadPhase {
        switch error {
        case LabServiceError.noSuchThread: return .gone
        case LabServiceError.failed(let message): return .failed(withoutErrorPrefix(message))
        case LabServiceError.engineTooOld: return .failed(LabListCopy.engineTooOld)
        case LabServiceError.engineUnavailable: return .failed(LabListCopy.engineUnavailable)
        default: return .failed(error.localizedDescription)
        }
    }

    /// The engine's stderr line starts "Error: "; the banner already says it couldn't read.
    private nonisolated static func withoutErrorPrefix(_ message: String) -> String {
        let prefix = "Error: "
        return message.hasPrefix(prefix) ? String(message.dropFirst(prefix.count)) : message
    }

    // MARK: - Gone

    private var gone: some View {
        VStack(spacing: 12) {
            Image(systemName: "questionmark.folder")
                .font(DS.symbol(22))
                .foregroundStyle(DS.Ink.p3)
                .accessibilityHidden(true)
            Text(LabThreadModel.goneMessage)
                .dsFont(.headline, .serif)
                .foregroundStyle(DS.Ink.p2)
                .multilineTextAlignment(.center)
                .fixedSize(horizontal: false, vertical: true)
            Button(LabThreadCopy.backToList, action: onBack)
                .buttonStyle(.dsSecondary)
        }
        .frame(maxWidth: .infinity)
        .padding(.top, 40)
        .padding(.horizontal, 28)
    }

    // MARK: - Page

    private func page(_ doc: LabThreadDocument) -> some View {
        let summary = lab.list?.threads.first { $0.slug == doc.slug }
        return VStack(alignment: .leading, spacing: 22) {
            header(doc, summary: summary)
            if let staleNote {
                DSBanner(tone: .info, accessibilityTitle: LabThreadCopy.staleTitle,
                         onDismiss: { self.staleNote = nil }) {
                    DSBannerText(title: LabThreadCopy.staleTitle,
                                 actions: [ProblemAction(LabThreadCopy.tryAgain) { attempt += 1 }])
                    LabTechnicalDetails(lines: [staleNote])
                }
            }
            if let stopNote, stopNote.revision == lab.revision {
                DSBanner(tone: .info, title: LabActions.noteBanner(stopNote.text),
                         onDismiss: { self.stopNote = nil })
            }
            let problemLines = LabThreadModel.problemLines(doc, summary: summary)
            if !problemLines.isEmpty {
                problems(doc, lines: problemLines)
            }
            believes(doc)
            whatChanged(doc)
            questions(doc)
            experiments(doc, summary: summary)
            sources(doc)
            talk(doc)
            if let history = LabThreadModel.historyLine(doc) {
                Text(history)
                    .font(DS.font(.caption))
                    .foregroundStyle(DS.Ink.p4)
                    .fixedSize(horizontal: false, vertical: true)
                    .padding(.top, 4)
            }
        }
    }

    private func header(_ doc: LabThreadDocument, summary: LabThreadSummary?) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(doc.title)
                .dsFont(.title, .serif, weight: .medium)
                .foregroundStyle(DS.Ink.p1)
                .fixedSize(horizontal: false, vertical: true)
            if !doc.question.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                InlineMarkdownText(doc.question)
                    .dsFont(.headline, .serif)
                    .foregroundStyle(DS.Ink.p2)
                    .fixedSize(horizontal: false, vertical: true)
                    .textSelection(.enabled)
            }
            HStack(alignment: .center, spacing: 8) {
                Text(LabThreadModel.header(doc, summary: summary))
                    .font(DS.font(.label))
                    .foregroundStyle(DS.Ink.p3)
                if LabThreadModel.isPrivate(visibility: doc.visibility, path: doc.path) {
                    LabPrivatePill()
                }
                Spacer(minLength: 8)
                ForEach(LabThreadModel.headerButtons(for: doc.status), id: \.title) { verb in
                    LabVerbButton(verb: verb, accessibilityText: "\(verb.title) \(doc.title)",
                                  prominent: verb == .approve,
                                  action: verbHandler.map { run in { run(verb, nil) } })
                }
                moreMenu(doc)
            }
            .padding(.top, 2)
            if doc.status == "proposed" {
                Text(LabThreadModel.proposalHint)
                    .font(DS.font(.caption))
                    .foregroundStyle(DS.Ink.p3)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
    }

    /// Pause, resume, close and reopen: rare, so they wait behind ⋯.
    @ViewBuilder
    private func moreMenu(_ doc: LabThreadDocument) -> some View {
        let verbs = LabThreadModel.menuVerbs(for: doc.status)
        if !verbs.isEmpty {
            let handler = verbHandler
            Menu {
                ForEach(verbs, id: \.title) { verb in
                    Button(verb.title) { handler?(verb, nil) }
                        .disabled(handler == nil)
                }
            } label: {
                // Named by an icon-only Label's title, not `.accessibilityLabel`: on
                // macOS 27 that modifier left a menu button reading its symbol's own
                // name as its label (#1024).
                Label("\(LabThreadCopy.more) for \(doc.title)", systemImage: "ellipsis.circle").labelStyle(.iconOnly)
                    .font(DS.font(.headline))
                    .foregroundStyle(DS.Ink.p3)
            }
            .menuStyle(.borderlessButton)
            .menuIndicator(.hidden)
            .fixedSize()
            .help(LabThreadCopy.moreHelp)
        }
    }

    /// A thread the engine couldn't read cleanly: one plain line, the engine's numbered
    /// list behind "Technical details". Every verb stays.
    private func problems(_ doc: LabThreadDocument, lines: [String]) -> some View {
        DSBanner(tone: .warning, accessibilityTitle: LabThreadModel.formatProblem) {
            Text(LabThreadModel.formatProblem)
                .font(DS.font(.label, weight: .semibold))
                .foregroundStyle(DS.Ink.p1)
                .fixedSize(horizontal: false, vertical: true)
            // `requestOpenKBNote`, not `openKBNote`: this is the thread's own page, which
            // inside the Lab leads back to the page already showing.
            LabTechnicalDetails(lines: lines,
                                action: ProblemAction(LabListCopy.openInKB) { appState.requestOpenKBNote(doc.slug) })
        }
    }

    /// "What Scout believes now": the thread's short standing, set apart, then its whole
    /// current understanding, with lists drawn as lists.
    @ViewBuilder
    private func believes(_ doc: LabThreadDocument) -> some View {
        let understanding = doc.understanding.trimmingCharacters(in: .whitespacesAndNewlines)
        if doc.standing != nil || !understanding.isEmpty {
            section(LabThreadModel.believesNow) {
                if let standing = doc.standing {
                    LabTextBlocksView(blocks: LabThreadModel.blocks(standing.text), emphasis: true)
                    Text(LabThreadModel.standingLine(standing, now: Date()))
                        .font(DS.font(.caption))
                        .foregroundStyle(DS.Ink.p3)
                }
                if !understanding.isEmpty {
                    LabTextBlocksView(blocks: LabThreadModel.blocks(understanding))
                        .padding(.top, doc.standing == nil ? 0 : 4)
                }
            }
        }
    }

    /// "What changed": what is running, then results and timeline as one list, newest
    /// first, then "N older".
    @ViewBuilder
    private func whatChanged(_ doc: LabThreadDocument) -> some View {
        let lines = LabThreadModel.whatChanged(doc)
        if !lines.isEmpty || !doc.inProgress.isEmpty {
            let split = LabThreadModel.changesSplit(lines)
            let now = Date()
            let open: (String) -> Void = { openKBNote?($0) }
            section(LabThreadModel.whatChangedTitle) {
                ForEach(Array(doc.inProgress.enumerated()), id: \.offset) { _, r in
                    LabRunningRow(item: r, open: open)
                }
                ForEach(Array(split.shown.enumerated()), id: \.offset) { _, line in
                    LabChangeRow(line: line, now: now, open: open)
                }
                if !split.older.isEmpty {
                    LabDisclosure(title: "\(split.older.count) \(LabThreadCopy.older)", isOpen: $showsOlderChanges)
                    if showsOlderChanges {
                        ForEach(Array(split.older.enumerated()), id: \.offset) { _, line in
                            LabChangeRow(line: line, now: now, open: open)
                        }
                    }
                }
            }
        }
    }

    @ViewBuilder
    private func questions(_ doc: LabThreadDocument) -> some View {
        // A thread with no questions at all shows no section, not "(0)".
        if let title = LabThreadModel.openQuestionsTitle(doc) {
            questionsSection(doc, title: title)
        }
    }

    private func questionsSection(_ doc: LabThreadDocument, title: String) -> some View {
        section(title) {
            ForEach(Array(doc.open.enumerated()), id: \.offset) { _, q in
                LabQuestionRow(question: q, experimentIDs: LabThreadModel.experimentIDs(targeting: q.qid, in: doc),
                               threadStatus: doc.status)
            }
            if !doc.answered.isEmpty {
                LabDisclosure(title: LabThreadModel.answeredTitle(doc), isOpen: $showsClosedQuestions)
                if showsClosedQuestions {
                    ForEach(Array(doc.answered.enumerated()), id: \.offset) { _, q in
                        LabQuestionRow(question: q, experimentIDs: LabThreadModel.experimentIDs(targeting: q.qid, in: doc),
                                       threadStatus: doc.status)
                    }
                }
            }
        }
    }

    @ViewBuilder
    private func experiments(_ doc: LabThreadDocument, summary: LabThreadSummary?) -> some View {
        if !doc.experiments.isEmpty || doc.privateExperiments > 0 {
            section(LabThreadCopy.experiments) {
                ForEach(Array(doc.experiments.enumerated()), id: \.offset) { _, e in
                    let detail = LabThreadModel.detail(for: e.eid, in: summary)
                    LabExperimentRow(
                        experiment: e,
                        line: LabThreadModel.experimentLine(e, detail: detail),
                        terms: LabThreadModel.experimentTerms(e),
                        actions: LabThreadModel.experimentActions(e, threadStatus: doc.status, detail: detail),
                        onAction: verbHandler.map { run in { verb in run(verb, e.eid) } },
                        threadStatus: doc.status)
                }
                if doc.privateExperiments > 0 {
                    Text(LabThreadModel.privateExperimentsLine(doc.privateExperiments))
                        .font(DS.font(.caption))
                        .foregroundStyle(DS.Ink.p4)
                }
            }
        }
    }

    /// "Sources (n)": the notes the thread rests on, newest first, five at a time.
    @ViewBuilder
    private func sources(_ doc: LabThreadDocument) -> some View {
        if !doc.evidence.isEmpty {
            let shown = LabThreadModel.sourcesShown(total: doc.evidence.count, pages: sourcePages)
            section(LabThreadModel.sourcesHeading(doc.evidence.count)) {
                let now = Date()
                ForEach(Array(LabThreadModel.sourcesNewestFirst(doc).prefix(shown).enumerated()), id: \.offset) { _, ev in
                    LabSourceRow(evidence: ev, now: now, isVaultFile: isVaultFile) { openKBNote?($0) }
                }
                if let more = LabThreadModel.moreSourcesLabel(total: doc.evidence.count, shown: shown) {
                    Button(more) { sourcePages += 1 }
                        .buttonStyle(.ds(.link, size: .small))
                }
            }
        }
    }

    /// The thread's own comments and the one composer: a comment on the thread, a question
    /// or an experiment, or a new question. A rejected thread takes no comments until it is
    /// reopened (ruling R5).
    @ViewBuilder
    private func talk(_ doc: LabThreadDocument) -> some View {
        if LabThreadModel.canComment(status: doc.status) {
            section(LabThreadCopy.talk) {
                LabCommentList(comments: doc.comments, status: doc.status)
                LabCommentComposer(choices: LabCommentComposer.choices(for: doc), writing: writing,
                                   onSubmit: sendComment)
            }
        } else if !doc.comments.isEmpty {
            section(LabThreadCopy.talk) {
                LabCommentList(comments: doc.comments, status: doc.status)
            }
        }
    }

    private func section<Content: View>(_ title: String, @ViewBuilder _ content: () -> Content) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            LabSectionHeading(title)
            content()
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}

/// The thread page's fixed words (the model holds the ones tests pin).
nonisolated enum LabThreadCopy {
    static let running = "running"
    static let undated = "undated"
    static let experiments = "Experiments"
    static let talk = "Talk to Scout"
    static let older = "older"
    static let more = "More actions"
    static let moreHelp = "Pause, resume, close or reopen this thread"
    static let backToList = "Back to the list"
    static let tryAgain = "Try again"
    static let failedTitle = "Scout couldn't open this thread just now."
    static let staleTitle = "Scout couldn't refresh this thread, so this is the copy from earlier."
}
