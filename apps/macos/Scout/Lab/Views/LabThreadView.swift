import SwiftUI

/// Where the thread page is: reading, showing a thread, gone, or failed.
nonisolated enum LabThreadPhase: Equatable, Sendable {
    case loading
    case loaded(LabThreadDocument)
    /// `lab show` says there is no such thread (rejected and cleaned up,
    /// renamed, or made private while the page was open).
    case gone
    case failed(String)
}

/// One research thread's page, read through `scoutctl lab show` (`LabService.thread`).
/// It reloads whenever the list changes (`LabService.revision`), so a research run's
/// write shows up while the page is open, and a thread that disappears turns into
/// the gone state rather than a page of stale actions.
struct LabThreadView: View {
    @EnvironmentObject var lab: LabService
    @EnvironmentObject var appState: AppState

    let slug: String
    /// Clears the list's selection ("Back to the list" from the gone state).
    var onBack: () -> Void = {}
    /// Runs an owner verb; the String is the EID for an experiment's action.
    /// nil until Task 8 wires the verbs: the buttons show, disabled.
    var onVerb: ((LabVerb, String?) -> Void)? = nil

    @State private var phase: LabThreadPhase
    @State private var attempt = 0
    @State private var showsClosedQuestions = false
    @State private var showsOlderTimeline = false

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
            .task(id: "\(slug)#\(lab.revision)#\(attempt)") { await load() }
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
        let next = await Self.read(slug, lab: lab, appState: appState)
        guard !Task.isCancelled else { return }
        phase = next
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
        case LabServiceError.failed(let message): return .failed(message)
        case LabServiceError.engineTooOld: return .failed(LabListCopy.engineTooOld)
        case LabServiceError.engineUnavailable: return .failed(LabListCopy.engineUnavailable)
        default: return .failed(error.localizedDescription)
        }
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
            if !doc.problems.isEmpty {
                problems(doc)
            }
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
            if !doc.comments.isEmpty {
                section(LabThreadCopy.comments) {
                    LabCommentList(comments: doc.comments)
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
            Text(LabThreadModel.header(doc, summary: summary))
                .font(DS.font(.label))
                .foregroundStyle(DS.Ink.p3)
            let verbs = LabThreadModel.verbs(for: doc.status)
            if !verbs.isEmpty {
                HStack(spacing: 6) {
                    ForEach(verbs, id: \.title) { verb in
                        LabVerbButton(verb: verb, accessibilityText: "\(verb.title) \(doc.title)",
                                      action: onVerb.map { run in { run(verb, nil) } })
                    }
                }
                .padding(.top, 2)
            }
        }
    }

    /// Review Focus 2: the problems show above the sections, and every verb stays.
    private func problems(_ doc: LabThreadDocument) -> some View {
        DSBanner(tone: .warning, accessibilityTitle: LabThreadModel.formatProblem) {
            Text(LabThreadModel.formatProblem)
                .font(DS.font(.label, weight: .semibold))
                .foregroundStyle(DS.Ink.p1)
                .fixedSize(horizontal: false, vertical: true)
            ForEach(Array(doc.problems.enumerated()), id: \.offset) { _, p in
                Text(LabThreadModel.problemLine(p))
                    .font(DS.font(.label, .mono))
                    .foregroundStyle(DS.Ink.p2)
                    .fixedSize(horizontal: false, vertical: true)
            }
            DSBannerActions(actions: [ProblemAction(LabThreadCopy.openInKB) { appState.requestOpenKBNote(doc.slug) }])
        }
    }

    private func questions(_ doc: LabThreadDocument) -> some View {
        section(LabThreadModel.openQuestionsTitle(doc)) {
            ForEach(Array(doc.open.enumerated()), id: \.offset) { _, q in
                LabQuestionRow(question: q, experimentIDs: LabThreadModel.experimentIDs(targeting: q.qid, in: doc))
            }
            if !doc.answered.isEmpty {
                LabDisclosure(title: LabThreadModel.answeredTitle(doc), isOpen: $showsClosedQuestions)
                if showsClosedQuestions {
                    ForEach(Array(doc.answered.enumerated()), id: \.offset) { _, q in
                        LabQuestionRow(question: q, experimentIDs: LabThreadModel.experimentIDs(targeting: q.qid, in: doc))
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
                        actions: LabThreadModel.experimentActions(e, threadStatus: doc.status, detail: detail),
                        onAction: onVerb.map { run in { verb in run(verb, e.eid) } })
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
