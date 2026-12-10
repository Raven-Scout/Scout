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
/// It reloads whenever the list changes (`LabService.revision`) or a file in the thread's
/// folder does (`LabService.threadEdit`), so a research run's write shows up while the
/// page is open, and a thread that disappears turns into the gone state rather than a
/// page of stale actions.
struct LabThreadView: View {
    @EnvironmentObject var lab: LabService
    @EnvironmentObject var appState: AppState
    @Environment(\.undoManager) private var undoManager

    let slug: String
    /// Clears the list's selection ("Back to the list" from the gone state).
    var onBack: () -> Void = {}
    /// Runs an owner verb; the String is the EID for an experiment's action.
    /// nil (the app's case) runs it through `LabActions`; tests pass their own.
    var onVerb: ((LabVerb, String?) -> Void)? = nil

    @State private var phase: LabThreadPhase
    @State private var attempt = 0
    @State private var showsClosedQuestions = false
    @State private var showsOlderTimeline = false
    @State private var showsOlderLatest = false
    /// True while a verb's write runs: the verb buttons show disabled.
    @State private var writing = false
    /// A veto or stop waiting for the owner's yes.
    @State private var confirming: LabOp?
    /// A stop's "the stop is pending: …" line and the list revision it arrived at. It
    /// shows until dismissed or the list next changes (the run stopped, or anything else).
    @State private var stopNote: (text: String, revision: Int)?
    /// The `pageKey` whose load last re-read the list (`afterLoad`).
    @State private var refreshedPage: String?

    /// The timeline entries shown before "older".
    static let timelineShown = 5

    /// `initialPhase` lets tests render a state without running `lab show`.
    init(slug: String, initialPhase: LabThreadPhase = .loading,
         onBack: @escaping () -> Void = {}, onVerb: ((LabVerb, String?) -> Void)? = nil) {
        self.slug = slug
        self.onBack = onBack
        self.onVerb = onVerb
        _phase = State(initialValue: initialPhase)
    }

    var body: some View {
        content
            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
            .task(id: Self.loadKey(slug: slug, revision: lab.revision, threadEdit: lab.threadEdit(slug),
                                   attempt: attempt)) { await load() }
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
        case .edit:
            appState.requestOpenKBNote(slug)
        case .open:
            guard case .loaded(let doc) = phase,
                  let target = doc.experiments.first(where: { $0.eid == eid })?.target else { return }
            appState.requestOpenKBNote(target)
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

    /// A question row's composer, or none on a rejected thread (ruling R5).
    private func questionComment(_ q: LabQuestion, in doc: LabThreadDocument) -> ((String) async -> Bool)? {
        guard LabThreadModel.canComment(status: doc.status) else { return nil }
        return comment(on: .question(q.qid))
    }

    /// An experiment row's composer, or none on a rejected thread (ruling R5). A guard, not a
    /// `? closure : nil` ternary: older Xcode (26.3) can't type an optional async closure from that.
    private func experimentComment(_ e: LabExperiment, in doc: LabThreadDocument) -> ((String) async -> Bool)? {
        guard LabThreadModel.canComment(status: doc.status) else { return nil }
        return comment(on: .experiment(e.eid))
    }

    /// The composer's send for a comment on `target`. It waits for an in-flight write, as
    /// the verb buttons do, and holds the others off while it runs. A send refused here
    /// returns false, so the composer keeps the text.
    private func comment(on target: LabCommentTarget) -> (String) async -> Bool {
        let actions = actions
        return { [slug, undoManager] text in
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
            DSBanner(tone: .error, title: LabThreadCopy.failed(message),
                     actions: [ProblemAction(LabThreadCopy.tryAgain) { phase = .loading; attempt += 1 }])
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
        let next = await Self.read(slug, lab: lab, appState: appState)
        guard !Task.isCancelled else { return }
        phase = next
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

    /// `running_detail` lives outside the vault and fires no file event, so a page that
    /// just opened (or was retried) re-reads the list once, for a current elapsed time and
    /// Stop. A reload the list's own change caused doesn't, so the two can't drive each
    /// other; `refresh` coalesces with a read already running.
    static func afterLoad(_ phase: LabThreadPhase, isNewPage: Bool, lab: LabService) async {
        guard isNewPage, case .loaded = phase else { return }
        await lab.refresh()
    }

    /// Reads `slug`'s page. Only a page that loaded marks its Scout replies seen:
    /// a gone or failed one leaves the badge alone.
    static func read(_ slug: String, lab: LabService, appState: AppState) async -> LabThreadPhase {
        do {
            let doc = try await lab.thread(slug)
            if !Task.isCancelled {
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
            if let stopNote, stopNote.revision == lab.revision {
                DSBanner(tone: .info, title: LabActions.noteBanner(stopNote.text),
                         onDismiss: { self.stopNote = nil })
            }
            let problemLines = LabThreadModel.problemLines(doc, summary: summary)
            if !problemLines.isEmpty {
                problems(doc, lines: problemLines)
            }
            standing(doc)
            latest(doc)
            section(LabThreadCopy.question) {
                InlineMarkdownText(doc.question)
                    .dsFont(.headline, .serif)
                    .foregroundStyle(DS.Ink.p1)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if !doc.understanding.isEmpty {
                section(LabThreadCopy.understanding) {
                    InlineMarkdownText(doc.understanding)
                        .dsFont(.body, .serif)
                        .foregroundStyle(DS.Ink.p2)
                        .lineSpacing(2)
                        .fixedSize(horizontal: false, vertical: true)
                        .textSelection(.enabled)
                }
            }
            questions(doc)
            experiments(doc, summary: summary)
            timeline(doc)
            if !doc.evidence.isEmpty {
                section(LabThreadCopy.evidence) {
                    ForEach(Array(doc.evidence.enumerated()), id: \.offset) { _, ev in
                        LabEvidenceRow(evidence: ev) { appState.requestOpenKBNote(ev.target) }
                    }
                }
            }
            // A rejected thread takes no comments until it is reopened (ruling R5).
            if LabThreadModel.canComment(status: doc.status) {
                section(LabThreadCopy.comments) {
                    LabCommentList(comments: doc.comments, status: doc.status)
                    LabCommentComposer(target: .thread, writing: writing, onSubmit: comment(on: .thread))
                }
            } else if !doc.comments.isEmpty {
                section(LabThreadCopy.comments) {
                    LabCommentList(comments: doc.comments, status: doc.status)
                }
            }
        }
    }

    private func header(_ doc: LabThreadDocument, summary: LabThreadSummary?) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(doc.title)
                .dsFont(.title, .serif, weight: .medium)
                .foregroundStyle(DS.Ink.p1)
                .fixedSize(horizontal: false, vertical: true)
            HStack(spacing: 8) {
                Text(LabThreadModel.header(doc, summary: summary))
                    .font(DS.font(.label))
                    .foregroundStyle(DS.Ink.p3)
                if LabThreadModel.isPrivate(visibility: doc.visibility, path: doc.path) {
                    LabPrivatePill()
                }
            }
            let verbs = LabThreadModel.verbs(for: doc.status)
            if !verbs.isEmpty {
                HStack(spacing: 6) {
                    ForEach(verbs, id: \.title) { verb in
                        LabVerbButton(verb: verb, accessibilityText: "\(verb.title) \(doc.title)",
                                      action: verbHandler.map { run in { run(verb, nil) } })
                    }
                }
                .padding(.top, 2)
            }
        }
    }

    /// Review Focus 2: the problems (and a broken list row's error) show above the
    /// sections, and every verb stays.
    private func problems(_ doc: LabThreadDocument, lines: [String]) -> some View {
        DSBanner(tone: .warning, accessibilityTitle: LabThreadModel.formatProblem) {
            Text(LabThreadModel.formatProblem)
                .font(DS.font(.label, weight: .semibold))
                .foregroundStyle(DS.Ink.p1)
                .fixedSize(horizontal: false, vertical: true)
            ForEach(Array(lines.enumerated()), id: \.offset) { _, line in
                Text(line)
                    .font(DS.font(.label, .mono))
                    .foregroundStyle(DS.Ink.p2)
                    .fixedSize(horizontal: false, vertical: true)
            }
            DSBannerActions(actions: [ProblemAction(LabThreadCopy.openInKB) { appState.requestOpenKBNote(doc.slug) }])
        }
    }

    /// "Where it stands": the owner's few lines and how old they are.
    @ViewBuilder
    private func standing(_ doc: LabThreadDocument) -> some View {
        if let standing = doc.standing {
            section(LabThreadCopy.standing) {
                InlineMarkdownText(standing.text)
                    .dsFont(.body, .serif)
                    .foregroundStyle(DS.Ink.p1)
                    .lineSpacing(2)
                    .fixedSize(horizontal: false, vertical: true)
                    .textSelection(.enabled)
                Text(LabThreadModel.standingLine(standing, now: Date()))
                    .font(DS.font(.caption))
                    .foregroundStyle(DS.Ink.p3)
            }
        }
    }

    /// "Latest results": what is running, then the newest finished results, then "N older".
    @ViewBuilder
    private func latest(_ doc: LabThreadDocument) -> some View {
        if !doc.feed.isEmpty || !doc.inProgress.isEmpty {
            let split = LabThreadModel.feedSplit(doc)
            let now = Date()
            let open: (String) -> Void = { appState.requestOpenKBNote($0) }
            section(LabThreadCopy.latest) {
                ForEach(Array(doc.inProgress.enumerated()), id: \.offset) { _, r in
                    LabRunningRow(item: r, open: open)
                }
                ForEach(Array(split.shown.enumerated()), id: \.offset) { _, item in
                    LabFeedRow(item: item, now: now, open: open)
                }
                if !split.older.isEmpty {
                    LabDisclosure(title: "\(split.older.count) \(LabThreadCopy.older)", isOpen: $showsOlderLatest)
                    if showsOlderLatest {
                        ForEach(Array(split.older.enumerated()), id: \.offset) { _, item in
                            LabFeedRow(item: item, now: now, open: open)
                        }
                    }
                }
            }
        }
    }

    @ViewBuilder
    private func questions(_ doc: LabThreadDocument) -> some View {
        // A thread with no questions at all shows no section, not "(0 of 0 open)".
        if let title = LabThreadModel.openQuestionsTitle(doc) {
            questionsSection(doc, title: title)
        }
    }

    private func questionsSection(_ doc: LabThreadDocument, title: String) -> some View {
        section(title) {
            ForEach(Array(doc.open.enumerated()), id: \.offset) { _, q in
                LabQuestionRow(question: q, experimentIDs: LabThreadModel.experimentIDs(targeting: q.qid, in: doc),
                               threadStatus: doc.status, writing: writing, onComment: questionComment(q, in: doc))
            }
            if !doc.answered.isEmpty {
                LabDisclosure(title: LabThreadModel.answeredTitle(doc), isOpen: $showsClosedQuestions)
                if showsClosedQuestions {
                    ForEach(Array(doc.answered.enumerated()), id: \.offset) { _, q in
                        LabQuestionRow(question: q, experimentIDs: LabThreadModel.experimentIDs(targeting: q.qid, in: doc),
                                       threadStatus: doc.status, writing: writing, onComment: questionComment(q, in: doc))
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
                        threadStatus: doc.status,
                        writing: writing,
                        onComment: experimentComment(e, in: doc))
                }
                if doc.privateExperiments > 0 {
                    Text(LabThreadModel.privateExperimentsLine(doc.privateExperiments))
                        .font(DS.font(.caption))
                        .foregroundStyle(DS.Ink.p4)
                }
            }
        }
    }

    @ViewBuilder
    private func timeline(_ doc: LabThreadDocument) -> some View {
        let entries = LabThreadModel.timelineNewestFirst(doc)
        if !entries.isEmpty {
            section(LabThreadCopy.timeline) {
                ForEach(Array(entries.prefix(Self.timelineShown).enumerated()), id: \.offset) { _, t in
                    LabTimelineRow(entry: t)
                }
                if entries.count > Self.timelineShown {
                    LabDisclosure(title: LabThreadCopy.older, isOpen: $showsOlderTimeline)
                    if showsOlderTimeline {
                        ForEach(Array(entries.dropFirst(Self.timelineShown).enumerated()), id: \.offset) { _, t in
                            LabTimelineRow(entry: t)
                        }
                    }
                }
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
    static let standing = "Where it stands"
    static let latest = "Latest results"
    static let running = "running"
    static let undated = "undated"
    static let question = "Question"
    static let understanding = "Understanding"
    static let experiments = "Experiments"
    static let timeline = "Timeline"
    static let evidence = "Evidence"
    static let comments = "Comments"
    static let older = "older"
    static let backToList = "Back to the list"
    static let openInKB = "Open in Knowledge Base"
    static let tryAgain = "Try again"
    static func failed(_ m: String) -> String { "Couldn't read this thread: \(m)" }
}
