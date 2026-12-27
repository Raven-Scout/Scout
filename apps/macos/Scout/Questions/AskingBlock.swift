import SwiftUI

/// What "Scout is asking" holds, worked out from the questions without drawing anything (design D8).
nonisolated enum AskingBlockModel {
    /// The block's name, which a question opened from it carries in its crumbs.
    static let title = BriefingBreadcrumb.askingBlock
    static let allQuestions = "All questions ›"
    static let answer = "Answer"
    /// The Questions page has the rest.
    static let rowLimit = 5

    nonisolated struct Content: Equatable, Sendable {
        /// The first `rowLimit` open questions, in the document's order (by due date, then age).
        let rows: [Question]
        /// Every open question in the space, the ones past the rows included.
        let openCount: Int
        var countLabel: String { "\(openCount) open" }
    }

    /// The block's rows and count, or nil when it is not drawn: on an earlier day, while the list is
    /// searched (a search asks for action items, as it hides the rail's cards below the list), with no
    /// questions read (`holdsQuestions`), and with no open question in `space`. `space` nil is every space;
    /// a question with no space (a digest row) shows only under every space, as on the Questions page.
    static func content(document: QuestionsDocument?, availability: QuestionsAvailability, showsToday: Bool,
                        space: String?, searching: Bool) -> Content? {
        guard showsToday, !searching, let document, holdsQuestions(availability) else { return nil }
        let open = document.questions.filter { $0.state == .open && (space == nil || $0.space == space) }
        guard !open.isEmpty else { return nil }
        return Content(rows: Array(open.prefix(rowLimit)), openCount: open.count)
    }

    /// Whether a document read earlier is still shown: after a good read, and after a failed re-read (a busy
    /// lock passes), whose last good list stays as it does on the Questions page, so the block and an answer
    /// being typed in it don't blink out. Never on an engine without `questions` or with no engine, which say
    /// the list is not to be trusted at all.
    static func holdsQuestions(_ availability: QuestionsAvailability) -> Bool {
        switch availability {
        case .ready, .failed: true
        case .loading, .engineTooOld, .engineUnavailable: false
        }
    }

    /// The first word of a row's meta line: its reason's label, or where a digest row came from.
    static func reasonLine(for q: Question, in document: QuestionsDocument?) -> String {
        q.source == "digest" ? QuestionsListModel.fromTheDigest : QuestionsListModel.reasonLabel(for: q, in: document)
    }

    // MARK: - Accessibility identifiers

    static let blockID = "asking-block"
    static let allQuestionsID = "asking-all-questions"
    /// A row's text, which opens the question's page.
    static func openID(_ id: String) -> String { "asking-open-\(id)" }
    /// A row's Answer button.
    static func answerID(_ id: String) -> String { "asking-answer-\(id)" }
    /// A row's quick action: `asking-snooze-<id>`, `asking-decide-<id>`, `asking-dismiss-<id>`.
    static func actionID(_ action: QuestionsListModel.QuickAction, _ id: String) -> String {
        "asking-\(action.rawValue)-\(id)"
    }
    /// The answer bar of a row.
    static func barID(_ id: String) -> String { QuestionsListModel.answerBarID(id) }
}

/// "Scout is asking" on the Daily Briefing, under Today's focus (design D8, the prototype's `.asks`): the
/// open questions of the shown space, five at most, each with an Answer chip that opens the answer bar, and
/// a link to the Questions page. Drawn only as `AskingBlockModel.content` says; hidden, it takes no room.
///
/// The answer bar is the one the Questions page opens, and floats the same way: the open row publishes where
/// it goes and the scroll view the block sits in draws it (`questionAnswerBar`, which the Daily Briefing puts
/// on its list), so the rows and sections under it stay where they are. One bar is open at a time, a comment
/// or agent bar of an action item included (`rowBar`).
///
/// It watches the questions itself, so a re-read redraws the block and not the day's list. A failed answer
/// shows under the bar's field, as on the Questions page.
struct AskingBlock: View {
    @ObservedObject var service: QuestionsService
    /// The Daily Briefing shows today.
    let showsToday: Bool
    /// The Daily Briefing's space filter; nil is every space.
    let space: String?
    let searching: Bool
    let write: QuestionsView.Write
    /// The page's today, for "by Fri".
    let today: Date
    /// A click on a row's text: opens the question's page.
    let open: (String) -> Void
    let allQuestions: () -> Void

    @EnvironmentObject private var undo: VaultUndoController
    @Environment(\.undoManager) private var undoManager
    @Environment(\.calendar) private var calendar
    @Environment(\.locale) private var locale
    /// The Daily Briefing's one open row bar: a question's answer bar and an action item's bar never show
    /// together.
    @Environment(\.rowBar) private var rowBar

    /// The open answer bar and the answers typed so far.
    @State private var answers: QuestionAnswerDrafts
    /// Questions with a write running: their buttons are off.
    @State private var busy: Set<String> = []
    /// The row under the pointer: its quick actions are at full strength.
    @State private var hovered: String?
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    /// - Parameter answering, draft: the answer bar open at first, and its text (tests start with one open).
    init(service: QuestionsService, showsToday: Bool, space: String?, searching: Bool,
         write: @escaping QuestionsView.Write, today: Date, open: @escaping (String) -> Void,
         allQuestions: @escaping () -> Void, answering: String? = nil, draft: String = "") {
        self.service = service
        self.showsToday = showsToday
        self.space = space
        self.searching = searching
        self.write = write
        self.today = today
        self.open = open
        self.allQuestions = allQuestions
        _answers = State(initialValue: QuestionAnswerDrafts(answering: answering, draft: draft))
    }

    private var content: AskingBlockModel.Content? {
        AskingBlockModel.content(document: service.document, availability: service.availability,
                                 showsToday: showsToday, space: space, searching: searching)
    }

    var body: some View {
        // The stack is there even with nothing in it, so the re-read below is seen while the block is hidden.
        VStack(alignment: .leading, spacing: 0) {
            if let content {
                box(content)
                    // The prototype's `.col { gap: 22px }` above, less the 12 pt Today's focus leaves under
                    // itself; the next section's heading brings its own room.
                    .padding(.top, 10)
            }
        }
        // A re-read that no longer lists a question as open (a run settled it, or it was answered elsewhere)
        // closes its answer bar and drops its draft.
        .onChange(of: service.document) { _, document in answers.keep(openIn: document) }
        // An action item's comment or agent bar opened (by its key: a click already closed this one).
        .onChange(of: rowBar?.wrappedValue) { _, bar in
            if bar != nil { answers.close() }
        }
    }

    private func box(_ content: AskingBlockModel.Content) -> some View {
        VStack(alignment: .leading, spacing: 0) {
            header(content)
                .padding(.bottom, 6)
            ForEach(Array(content.rows.enumerated()), id: \.element.id) { index, question in
                if index > 0 {
                    EditorialRule(color: Self.rule)
                }
                row(question)
            }
        }
        // The prototype's `.asks { padding: 14px 16px 10px }`.
        .padding(.top, 14)
        .padding(.horizontal, 16)
        .padding(.bottom, 10)
        .frame(maxWidth: .infinity, alignment: .leading)
        // The questions' cobalt as a wash, as the "Question" pill draws it (`DS.pillColors(.attention)`).
        .background {
            RoundedRectangle(cornerRadius: 12)
                .fill(DS.Attention.you.opacity(DS.ContrastPairs.statusWashOpacity))
        }
        .overlay {
            RoundedRectangle(cornerRadius: 12)
                .strokeBorder(Self.rule, lineWidth: 1)
                .allowsHitTesting(false)
        }
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier(AskingBlockModel.blockID)
    }

    /// The box's hairline and the rule between two rows (the prototype draws both in one soft blue).
    private static let rule = DS.Attention.you.opacity(DS.pillStrokeOpacity)

    private func header(_ content: AskingBlockModel.Content) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 10) {
            Text(AskingBlockModel.title)
                .dsFont(.title, .serif, weight: .medium)
                .foregroundStyle(DS.Attention.you)
                .fixedSize()
                .accessibilityAddTraits(.isHeader)
            tag(content.countLabel)
            Spacer(minLength: 8)
            Button(AskingBlockModel.allQuestions, action: allQuestions)
                .buttonStyle(.dsLink)
                .accessibilityIdentifier(AskingBlockModel.allQuestionsID)
                .help("Open the Questions page")
        }
    }

    private func row(_ question: Question) -> some View {
        let due = QuestionsListModel.dueLabel(for: question, today: today, calendar: calendar, locale: locale)
        let reason = AskingBlockModel.reasonLine(for: question, in: service.document)
        let id = question.id
        let isAnswering = answers.open == id
        return HStack(alignment: .center, spacing: 12) {
            Button { open(question.id) } label: {
                HStack(alignment: .top, spacing: 12) {
                    Circle()
                        .fill(DS.Attention.you)
                        .frame(width: 7, height: 7)
                        .padding(.top, 7)
                    VStack(alignment: .leading, spacing: 2) {
                        Text(QuestionsListModel.questionText(question))
                            .dsFont(.headline, .serif)
                            .foregroundStyle(DS.Ink.p1)
                            .multilineTextAlignment(.leading)
                            .fixedSize(horizontal: false, vertical: true)
                        HStack(alignment: .firstTextBaseline, spacing: 8) {
                            tag(reason)
                            if let due {
                                // The action items' due label (`ActionItemRow.meta`).
                                Text(due.text)
                                    .font(DS.font(.caption2))
                                    .foregroundStyle(due.urgency == .later ? DS.Ink.p3 : DS.Status.warn)
                            }
                        }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                }
            }
            .buttonStyle(.plainHit) // ds-guard: hit area: the row's own text opens the question
            .accessibilityLabel(QuestionsListModel.questionText(question))
            .accessibilityValue([reason, due?.text].compactMap { $0 }.joined(separator: ". "))
            .accessibilityIdentifier(AskingBlockModel.openID(question.id))
            .help("Open the question")
            if let space = question.space { SpaceChip(space: space) }
            quickActions(question, live: hovered == id || isAnswering)
            // A toggle: the same button closes the bar it opened.
            Button(AskingBlockModel.answer) {
                if !isAnswering { rowBar?.wrappedValue = nil }
                answers.toggle(id)
            }
            // A chip, the app's toggle: inverted while its bar is open, as a pressed filter chip.
            .buttonStyle(.dsChip(selected: isAnswering))
            .disabled(busy.contains(id))
            .accessibilityValue(isAnswering ? "answer bar open" : "")
            .accessibilityIdentifier(AskingBlockModel.answerID(id))
            // The bar sits under the chip and spans the row.
            .questionAnswerLauncher(id, source: isAnswering ? answerSource(id) : nil)
        }
        // The prototype's `.ask { padding: 9px 4px }`.
        .padding(.vertical, 9)
        .padding(.horizontal, 4)
        .contentShape(Rectangle())
        .onHover { inside in
            if inside { hovered = id } else if hovered == id { hovered = nil }
        }
        .questionAnswerRow(id)
    }

    /// Ask me tomorrow, Let Scout decide and Don't ask again, as on the Questions page's rows; Answer stays the
    /// titled chip after them. Faded at rest and full on the row's hover, by opacity alone, so nothing moves.
    private func quickActions(_ question: Question, live: Bool) -> some View {
        HStack(spacing: QuickIconButton.spacing) {
            ForEach([QuestionsListModel.QuickAction.snooze, .decide, .dismiss], id: \.self) { action in
                QuickIconButton(systemImage: action.systemImage,
                                label: "\(action.title): \(QuestionsListModel.questionText(question))",
                                help: action.help) {
                    if let op = action.op(for: question.id) { perform(op) }
                }
                .accessibilityIdentifier(AskingBlockModel.actionID(action, question.id))
            }
        }
        .disabled(busy.contains(question.id))
        .fixedSize()
        .opacity(live ? 1 : 0.55)
        .animation(reduceMotion ? nil : .easeOut(duration: 0.12), value: live)
    }

    /// The prototype's `.tag`: mono, 11 pt, quiet ink.
    private func tag(_ text: String) -> some View {
        Text(text)
            .font(DS.font(.caption, .mono, weight: .medium))
            .foregroundStyle(DS.Ink.p3)
    }

    // MARK: - Writes

    /// What the answer bar of question `id` needs while it is open.
    private func answerSource(_ id: String) -> QuestionAnswerSource {
        QuestionAnswerSource(
            draft: Binding(get: { answers[id] }, set: { answers[id] = $0 }),
            isOpen: Binding(get: { answers.open == id }, set: { if !$0 { answers.close(id) } }),
            enabled: !busy.contains(id),
            submit: { await answer(id, $0) },
            clickedOutside: { answers.close(id) })
    }

    /// Sends the answer bar's text: nil when it landed, or the line the bar shows under its field (the
    /// draft stays, so the answer can be sent again).
    private func answer(_ id: String, _ text: String) async -> String? {
        guard !busy.contains(id) else { return QuestionsListModel.stillWriting }
        busy.insert(id)
        defer { busy.remove(id) }
        switch await write(.answer(id: id, text: text), undoManager) {
        case .failure(let problem):
            // A question that is gone closes its bar on the re-read that follows, and the line under the field
            // goes with it: the window's overlay says why, as a quick action's failure does.
            if problem.kind == .notFound { undo.problem = problem }
            return QuestionsListModel.failureLine(problem)
        case .success(let done):
            if let failed = done.commitFailed { undo.problem = LabActions.commitProblem(failed) }
            return nil
        }
    }

    /// A quick action: one write at a time on a question. A failure lands in the window's write overlay, as
    /// the Questions page's do.
    private func perform(_ op: QuestionOp) {
        guard !busy.contains(op.id) else { return }
        busy.insert(op.id)
        if answers.open == op.id { answers.close(op.id) }
        Task {
            let result = await write(op, undoManager)
            busy.remove(op.id)
            switch result {
            case .failure(let problem):
                undo.problem = problem
            case .success(let done):
                if let failed = done.commitFailed { undo.problem = LabActions.commitProblem(failed) }
            }
        }
    }
}
