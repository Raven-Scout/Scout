import SwiftUI

/// The page of one of Scout's questions, over the Questions page or the Daily Briefing (design D8, the
/// prototype's `openQ`): a header with the questions' cobalt dot, the question and its chips; the note the
/// question sits in, with the passage beside it and a way into the note; the action item it is about, when
/// it names one; the answer field; and a bar pinned at the bottom with Send answer, Ask me tomorrow, Let
/// Scout decide and Don't ask again.
///
/// A question whose answer already waits for the next run shows its stamp and the answer in place of the
/// field, and only Undo in the bar. A snoozed one says until when and offers Ask now beside the usual four.
/// Once the list no longer holds the id (a run settled it), the page says so and only Back is left.
///
/// The page looks its question up by id on every pass, so it follows each re-read. Every write goes through
/// `write`; one that fails lands in the window's `VaultUndoController.problem`, as on the Questions page.
struct QuestionPage: View {
    let id: String
    @ObservedObject var service: QuestionsService
    let crumbs: [BriefingBreadcrumb.Crumb]
    /// The shown day's action items, for the action item row; empty on a page stack that has no day.
    var sections: [ActionSection] = []
    let write: QuestionsView.Write
    let onBack: () -> Void
    let onCrumb: (BriefingBreadcrumb.Crumb.Target) -> Void
    /// Opens a page over this one: the question's note, or the action item it is about.
    let onPush: (BriefingRoute) -> Void
    /// An answer, a snooze, "Let Scout decide" or "Don't ask again" landed: the page closes.
    let onDone: () -> Void
    /// The answer while the page is away under another (`PageDrafts`): read once, written on every change.
    var draft: Binding<String>? = nil
    var now: () -> Date = Date.init
    /// Gives the page slot's holder the keys when the question goes while its page shows: the answer field
    /// may have held them, and it is gone with the question.
    var holdKeys: () -> Void = {}

    @EnvironmentObject private var undo: VaultUndoController
    @Environment(\.undoManager) private var undoManager
    @Environment(\.askFieldFocused) private var askFieldFocused
    @Environment(\.calendar) private var calendar
    @Environment(\.locale) private var locale

    @State private var text = ""
    /// A write the page sent has not landed yet: its buttons are off.
    @State private var busy = false
    @FocusState private var pageFocused: Bool
    @FocusState private var editorFocused: Bool
    /// Tab brought the keys to the page: only then does its header show the ring (`BriefingPageRing`).
    @State private var keysByTab = false

    // MARK: - Words and identifiers

    static let goneLine = "Scout no longer asks this."
    static let leftLine = "Scout left this question next to that passage."
    static let openNote = "Open the note ›"
    static let aboutLabel = "About this action item"
    static let answerLabel = "Your answer"
    static let placeholder = "Write your answer…"
    static let readsLine = "Scout reads your answer on the next run. The run writes it into the note and removes the question."
    static let send = "Send answer"
    static let snooze = QuestionsListModel.QuickAction.snooze.title
    static let decide = QuestionsListModel.QuickAction.decide.title
    static let dismiss = QuestionsListModel.QuickAction.dismiss.title

    static let fieldID = "question-page-answer"
    static let sendID = "question-page-send"
    static let snoozeID = "question-page-snooze"
    static let decideID = "question-page-decide"
    static let dismissID = "question-page-dismiss"
    static let undoID = "question-page-undo"
    static let askNowID = "question-page-ask-now"
    static let openNoteID = "question-page-open-note"
    static let aboutID = "question-page-about"

    /// Where the action item row goes: the page of the action item tagged `tag` when `sections` (the shown
    /// day) has it, else its context note, which is there whether or not the day lists the action item.
    nonisolated static func aboutRoute(_ tag: String, in sections: [ActionSection]) -> BriefingRoute {
        if let key = ActionItemKey.tagged(tag, in: sections) { return .item(key) }
        return .note("\(VaultLayout.contextNotesDir)/\(tag).md")
    }

    /// What the Ask bar knows on this page: where the question sits and what it asks.
    nonisolated static func askContext(for question: Question) -> AskContext {
        .question(file: question.file, line: question.line, question: QuestionsListModel.questionText(question))
    }

    /// Under the stamp of a question with no answer of the owner's to quote.
    nonisolated static func waitingLine(for state: QuestionState) -> String? {
        switch state {
        case .deciding:  "Scout picks the most likely answer on the next run and notes that it guessed."
        case .dismissed: "Scout drops this question on the next run and does not ask it again."
        case .open, .snoozed, .answered: nil
        }
    }

    /// Whether "Your answer" heads the answer part: over the field (open, snoozed) and over a quoted answer.
    nonisolated static func showsAnswerLabel(_ question: Question) -> Bool {
        switch question.state {
        case .open, .snoozed: true
        case .answered: question.answer?.text?.isEmpty == false
        case .deciding, .dismissed: false
        }
    }

    /// "Snoozed until tomorrow", "Snoozed until Sat"; "Snoozed" when the engine gave no day.
    nonisolated static func snoozedLine(for question: Question, today: Date, calendar: Calendar,
                                        locale: Locale) -> String {
        let until = QuestionsListModel.snoozedLine(for: question, today: today, calendar: calendar, locale: locale)
        return until.hasPrefix("until") ? "Snoozed \(until)" : "Snoozed"
    }

    private var question: Question? { service.question(id) }
    private var canSend: Bool { !busy && QuestionsListModel.sendable(text) != nil && takesAnswer }
    /// The answer field shows: the question is open or snoozed.
    private var takesAnswer: Bool {
        guard let state = question?.state else { return false }
        return state == .open || state == .snoozed
    }
    private var pageOwnsKeys: Bool { pageFocused && !editorFocused }
    /// ⌘↩ is Send's: the answer field or the page holds the keys, and the Ask field does not.
    private var sendsOnCommit: Bool { (editorFocused || pageFocused) && !askFieldFocused }

    // MARK: - Body

    var body: some View {
        let question = self.question
        return BriefingPageFrame(crumbs: crumbs, pager: nil, onBack: onBack, onCrumb: onCrumb, onPage: { _ in }) {
            if let question { header(question) }
        } content: {
            if let question {
                content(question)
            } else if service.document != nil {
                // Nothing until the first read: a page opened before it is not "gone" yet.
                Text(Self.goneLine)
                    .dsFont(.headline, .serif)
                    .foregroundStyle(DS.Ink.p2)
                    .padding(.horizontal, 40)
                    .padding(.top, 28)
            }
        } bar: {
            if let question { bar(question) }
        }
        .preference(key: AskContextPreference.self, value: question.map(Self.askContext))
        .dsFocusContainer($pageFocused, showsCursor: pageOwnsKeys)
        .briefingPageTracksTab(pageFocused, byTab: $keysByTab)
        .onKeyPress(phases: .down) { press in
            guard let action = QuestionPageKeys.action(for: press.key, modifiers: press.modifiers,
                                                       editing: editorFocused, canSend: canSend)
            else { return .ignored }
            perform(action)
            return .handled
        }
        .pageTakesKeysBackOnClick { BriefingPageKeys.reclaim($pageFocused) }
        .onAppear {
            text = draft?.wrappedValue ?? ""
            // A turn later: until then the page's focus sink isn't in its window.
            DispatchQueue.main.async { pageFocused = true }
        }
        .onChange(of: text) { _, new in draft?.wrappedValue = new }
        .onChange(of: takesAnswer) { _, takes in
            // The field went with the question, or with its answer: the keys must not go with it.
            guard !takes else { return }
            holdKeys()
            if !askFieldFocused { BriefingPageKeys.reclaim($pageFocused) }
        }
    }

    private func perform(_ action: QuestionPageKeys.Action) {
        switch action {
        case .send: sendAnswer()
        case .back: onBack()
        }
    }

    // MARK: - Header

    private func header(_ question: Question) -> some View {
        BriefingPageHeader(dot: DS.Attention.you, ringed: pageOwnsKeys && keysByTab) {
            Text(QuestionsListModel.questionText(question))
                .foregroundStyle(DS.Ink.p1)
                .textSelection(.enabled)
        } meta: {
            let today = now()
            let due = QuestionsListModel.dueLabel(for: question, today: today, calendar: calendar, locale: locale)
            FlowLayout(spacing: 8, lineSpacing: 4) {
                if let space = question.space { SpaceChip(space: space) }
                DSPill("Question", tone: .attention)
                // A digest row has no reason of its own: it says where it came from.
                tag(question.source == "digest" ? "From the digest"
                    : QuestionsListModel.reasonLabel(for: question, in: service.document))
                if let asked = QuestionsListModel.askedLine(for: question, today: today, calendar: calendar) {
                    tag("· \(asked)")
                }
                if let due {
                    // The action items' due label (`ActionItemRow.meta`).
                    Text(due.text)
                        .font(DS.font(.caption2))
                        .foregroundStyle(due.urgency == .later ? DS.Ink.p3 : DS.Status.warn)
                        .accessibilityLabel("Due \(due.text)")
                }
                if question.state == .open, let stale = QuestionsListModel.staleLine(for: question) {
                    Text(stale)
                        .font(DS.font(.caption2))
                        .foregroundStyle(DS.Status.warn)
                }
                if question.state == .snoozed {
                    tag("· \(Self.snoozedLine(for: question, today: today, calendar: calendar, locale: locale))")
                }
            }
        }
    }

    /// The prototype's `.tag`: mono, 11 pt, quiet ink.
    private func tag(_ text: String) -> some View {
        Text(text)
            .font(DS.font(.caption, .mono, weight: .medium))
            .foregroundStyle(DS.Ink.p3)
    }

    // MARK: - Content

    private func content(_ question: Question) -> some View {
        // The prototype's `.mb` (22px 40px 28px) around a `.dcol` (720 wide, 20 between its parts).
        VStack(alignment: .leading, spacing: 20) {
            if question.source == "digest" {
                if let passage = QuestionsListModel.passageText(question) { passageText(passage) }
            } else {
                noteBox(question)
            }
            if let tag = question.about { aboutRow(tag) }
            answer(question)
        }
        .frame(maxWidth: 720, alignment: .leading)
        .padding(.horizontal, 40)
        .padding(.top, 22)
        .padding(.bottom, 28)
    }

    /// The prototype's `.lede`.
    private func passageText(_ passage: String) -> some View {
        Text(passage)
            .dsFont(.title, .serif)
            .foregroundStyle(DS.Ink.p1)
            .textSelection(.enabled)
            .fixedSize(horizontal: false, vertical: true)
    }

    /// The prototype's `.notebox`: where the question sits, the passage beside it, and the way into the note.
    private func noteBox(_ question: Question) -> some View {
        let passage = QuestionsListModel.passageText(question)
        return VStack(alignment: .leading, spacing: 8) {
            Text(question.file)
                .font(DS.font(.caption, .mono))
                .foregroundStyle(DS.Ink.p3)
                .textSelection(.enabled)
                .fixedSize(horizontal: false, vertical: true)
            if let passage { passageText(passage) }
            FlowLayout(spacing: 6, lineSpacing: 4) {
                if passage != nil {
                    Text(Self.leftLine)
                        .font(DS.font(.caption))
                        .foregroundStyle(DS.Ink.p3)
                }
                Button(Self.openNote) { onPush(.note(question.file)) }
                    .buttonStyle(.ds(.link, size: .small))
                    .accessibilityIdentifier(Self.openNoteID)
                    .help("Open \(question.file) over this page")
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .editorialCard(padding: 16, cornerRadius: 12)
    }

    /// The prototype's `.list .row` for the linked action item: its priority dot and title when the shown day
    /// has it, else its tag.
    private func aboutRow(_ tag: String) -> some View {
        let found = ActionItemKey.tagged(tag, in: sections)?.find(in: sections)
        let title = found?.task.plainSubject ?? "#\(tag)"
        return Button {
            onPush(Self.aboutRoute(tag, in: sections))
        } label: {
            HStack(alignment: .center, spacing: 10) {
                Circle()
                    .fill(found.map { DS.priorityColor($0.task.snoozedFromKind ?? $0.section.kind) } ?? DS.Ink.p3)
                    .frame(width: 8, height: 8)
                    .accessibilityHidden(true)
                VStack(alignment: .leading, spacing: 2) {
                    Text(Self.aboutLabel)
                        .font(DS.font(.caption, .mono, weight: .medium))
                        .foregroundStyle(DS.Ink.p3)
                    Text(title)
                        .dsFont(.headline, .serif, weight: .medium)
                        .foregroundStyle(DS.Ink.p1)
                        .lineLimit(2)
                        .multilineTextAlignment(.leading)
                }
                Spacer(minLength: 8)
                Text(verbatim: "›")
                    .font(DS.font(.body))
                    .foregroundStyle(DS.Ink.p3)
                    .accessibilityHidden(true)
            }
            .padding(.horizontal, 16)
            .padding(.vertical, 12)
            .frame(maxWidth: .infinity, alignment: .leading)
            .editorialCard(padding: 0, cornerRadius: 12)
        }
        .buttonStyle(.dsCard(cornerRadius: 12))
        .accessibilityLabel("\(Self.aboutLabel): \(title)")
        .accessibilityIdentifier(Self.aboutID)
        .help(found == nil ? "Open the context note of #\(tag)" : "Open this action item")
    }

    @ViewBuilder
    private func answer(_ question: Question) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            // Over the field, or over an answer to quote: not over the stamp of a question left to Scout or
            // dismissed, which has no answer of the owner's.
            if Self.showsAnswerLabel(question) { PageSectionLabel(Self.answerLabel) }
            switch question.state {
            case .open, .snoozed:
                editor
                Text(Self.readsLine)
                    .font(DS.font(.caption))
                    .foregroundStyle(DS.Ink.p3)
                    .fixedSize(horizontal: false, vertical: true)
            case .answered, .deciding, .dismissed:
                waiting(question)
            }
        }
    }

    /// The answer field (the prototype's `#qtext`, three rows): the question's serif on the recessed input
    /// surface, as the comment box. A plain Return is a new line; ⌘↩ sends; Esc gives the keys to the page.
    private var editor: some View {
        TextEditor(text: $text)
            .dsFont(.headline, .serif)
            .foregroundStyle(DS.Ink.p1)
            .focused($editorFocused)
            .scrollContentBackground(.hidden)
            .padding(.horizontal, 6)
            .padding(.vertical, 6)
            .frame(minHeight: 76, maxHeight: 200)
            .overlay(alignment: .topLeading) {
                if text.isEmpty {
                    Text(Self.placeholder)
                        .dsFont(.headline, .serif)
                        .foregroundStyle(DS.Ink.p3)
                        .padding(.horizontal, 11)
                        .padding(.vertical, 6)
                        .allowsHitTesting(false)
                        .accessibilityHidden(true)
                }
            }
            .neumorphicPressed(cornerRadius: 6)
            .dsFocusRing(editorFocused, cornerRadius: 6)
            .disabled(busy)
            .accessibilityLabel(Self.answerLabel)
            .accessibilityIdentifier(Self.fieldID)
            .onKeyPress(.escape, phases: .down) { _ in
                editorFocused = false
                DispatchQueue.main.async { pageFocused = true }
                return .handled
            }
    }

    /// In place of the field: the stamp, then the owner's answer quoted, or what the next run does.
    @ViewBuilder
    private func waiting(_ question: Question) -> some View {
        QuestionStamp(text: QuestionsListModel.stamp(for: question))
        if question.state == .answered, let answer = question.answer?.text, !answer.isEmpty {
            Text("\u{201C}\(answer)\u{201D}")
                .dsFont(.title, .serif)
                .italic()
                .foregroundStyle(DS.Ink.p1)
                .textSelection(.enabled)
                .fixedSize(horizontal: false, vertical: true)
                .padding(.horizontal, 14)
                .padding(.vertical, 10)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(RoundedRectangle(cornerRadius: 8).fill(DS.Paper.sunk))
        }
        if let line = Self.waitingLine(for: question.state) {
            Text(line)
                .font(DS.font(.body))
                .foregroundStyle(DS.Ink.p2)
                .fixedSize(horizontal: false, vertical: true)
        }
    }

    // MARK: - Bar

    private func bar(_ question: Question) -> some View {
        HStack(spacing: 8) {
            switch question.state {
            case .answered, .deciding, .dismissed:
                Button(QuestionsListModel.undo) { run(.reopen(id: id)) }
                    .buttonStyle(.ds(.secondary))
                    .accessibilityIdentifier(Self.undoID)
                    .help("Take it back: the question is open again")
            case .open, .snoozed:
                Button(action: sendAnswer) {
                    HStack(spacing: 6) {
                        Text(Self.send)
                        Text(ShortcutLabel.text(AppShortcut.commit))
                            .font(DS.font(.caption2, .mono, weight: .medium))
                            .accessibilityHidden(true)
                    }
                }
                .buttonStyle(.dsPrimary)
                // Only while the answer field or the page itself has the keys (`LabCommentComposer`'s rule):
                // ⌘↩ in the Ask bar, or anywhere else in the window, must not send the answer.
                .keyboardShortcut(sendsOnCommit ? AppShortcut.commit : nil)
                .disabled(QuestionsListModel.sendable(text) == nil)
                .accessibilityLabel(Self.send)
                .accessibilityIdentifier(Self.sendID)
                .help(ShortcutLabel.help(Self.send, AppShortcut.commit))
                if question.state == .snoozed {
                    Button(QuestionsListModel.askNow) { run(.reopen(id: id)) }
                        .buttonStyle(.ds(.secondary))
                        .accessibilityIdentifier(Self.askNowID)
                        .help("End the snooze: the question is open again")
                }
                Button(Self.snooze) { run(.snooze(id: id)) }
                    .buttonStyle(.ds(.secondary))
                    .accessibilityIdentifier(Self.snoozeID)
                    .help(QuestionsListModel.QuickAction.snooze.help)
                Button(Self.decide) { run(.decide(id: id)) }
                    .buttonStyle(.ds(.secondary))
                    .accessibilityIdentifier(Self.decideID)
                    .help(QuestionsListModel.QuickAction.decide.help)
                Button(Self.dismiss) { run(.dismiss(id: id)) }
                    .buttonStyle(.ds(.secondary))
                    .accessibilityIdentifier(Self.dismissID)
                    .help(QuestionsListModel.QuickAction.dismiss.help)
            }
        }
        .disabled(busy)
        .padding(.horizontal, 40)
        .padding(.vertical, 12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(DS.Paper.sunk)
        .overlay(alignment: .top) { EditorialRule() }
    }

    // MARK: - Writes

    private func sendAnswer() {
        guard takesAnswer, let answer = QuestionsListModel.sendable(text) else { return }
        run(.answer(id: id, text: answer))
    }

    /// One write at a time. A failure stays on the page with the answer still in the field; an answer, a
    /// snooze, a "decide" or a dismissal that landed closes the page, and a reopen leaves it on the question.
    private func run(_ op: QuestionOp) {
        guard !busy else { return }
        busy = true
        Task {
            let result = await write(op, undoManager)
            busy = false
            switch result {
            case .failure(let problem):
                undo.problem = problem
            case .success(let done):
                if let failed = done.commitFailed { undo.problem = LabActions.commitProblem(failed) }
                if case .reopen = op { return }
                if case .answer = op { text = "" }
                onDone()
            }
        }
    }
}
