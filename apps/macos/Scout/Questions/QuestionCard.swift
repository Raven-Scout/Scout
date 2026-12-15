import SwiftUI

/// One of Scout's questions on the Questions page (the prototype's `.qitem`), in one of three looks:
///
/// - open: the question, its space, the passage under it, a meta line (reason, "about #TAG", who asked
///   and when, the due label, "open for a week") and "Write an answer…", which opens the `AnswerBox` in
///   the card. Clicking the card's body opens the question (`onOpen`).
/// - snoozed: the question, "until Wed" and Ask now.
/// - waiting (`.qitem.answered`, faded): the question, the stamp, the answer quoted and Undo.
///
/// The card keeps no state: the page owns which box is open, the draft and which writes run.
struct QuestionCard: View {
    enum Look { case open, snoozed, waiting }

    let question: Question
    let look: Look
    /// For the reason's label (the engine's table).
    let document: QuestionsDocument?
    /// The answer box is open in this card.
    var answering = false
    @Binding var draft: String
    /// A write on this question is running: its buttons are off.
    var busy = false
    var onOpen: (String) -> Void = { _ in }
    var onWriteAnswer: () -> Void = {}
    var onSend: (String) -> Void = { _ in }
    var onCancel: () -> Void = {}
    /// Ask now (snoozed) and Undo (waiting): `.reopen`.
    var onReopen: () -> Void = {}

    @Environment(\.calendar) var calendar
    @Environment(\.locale) var locale

    /// The page's today, for "3 days ago" and "by Fri".
    var today = Date()

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            switch look {
            case .open: openBody
            case .snoozed: snoozedBody
            case .waiting: waitingBody
            }
        }
        .editorialCard(padding: 16, cornerRadius: 12)
        .opacity(look == .waiting ? 0.7 : 1)
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier(QuestionsListModel.cardID(question.id))
    }

    // MARK: - Open

    @ViewBuilder
    private var openBody: some View {
        // A real button, as the Daily Briefing's rows (`AskingBlock.row`): a tap gesture with hand-made button
        // traits could not be pressed by VoiceOver or the keyboard, and the list offers nothing else that
        // reaches the question's page. No text selection here: the page offers it.
        Button { onOpen(question.id) } label: {
            VStack(alignment: .leading, spacing: 10) {
                HStack(alignment: .top, spacing: 10) {
                    Circle()
                        .fill(DS.Attention.you)
                        .frame(width: 7, height: 7)
                        .padding(.top, 7)
                    questionText(size: .title)
                        .multilineTextAlignment(.leading)
                    if let space = question.space { SpaceChip(space: space) }
                }
                if let passage = QuestionsListModel.passageText(question) {
                    Text(passage)
                        .dsFont(.headline, .serif)
                        .foregroundStyle(DS.Ink.p2)
                        .multilineTextAlignment(.leading)
                        .fixedSize(horizontal: false, vertical: true)
                }
                meta
            }
            .frame(maxWidth: .infinity, alignment: .leading)
        }
        .buttonStyle(.plainHit) // ds-guard: hit area: the card's own text opens the question
        .accessibilityLabel(QuestionsListModel.questionText(question))
        .accessibilityValue(bodySummary)
        .accessibilityIdentifier(QuestionsListModel.openID(question.id))
        .help("Open the question")
        if answering {
            AnswerBox(text: $draft, onSend: onSend, onCancel: onCancel)
                .disabled(busy)
                .padding(.top, 4)
        } else {
            Button(QuestionsListModel.writeAnswer, action: onWriteAnswer)
                .buttonStyle(.dsPrimary)
                .disabled(busy)
                .accessibilityIdentifier(QuestionsListModel.answerID(question.id))
        }
    }

    private var meta: some View {
        let due = QuestionsListModel.dueLabel(for: question, today: today, calendar: calendar, locale: locale)
        return FlowLayout(spacing: 8, lineSpacing: 4) {
            ForEach(Array(metaTags.enumerated()), id: \.offset) { index, text in
                tag(index == 0 ? text : "· \(text)")
            }
            if let due {
                // The action items' due label (`ActionItemRow.meta`).
                Text(due.text)
                    .font(DS.font(.caption2))
                    .foregroundStyle(due.urgency == .later ? DS.Ink.p3 : DS.Status.warn)
                    .accessibilityLabel("Due \(due.text)")
            }
            if let stale = QuestionsListModel.staleLine(for: question) {
                Text(stale)
                    .font(DS.font(.caption2))
                    .foregroundStyle(DS.Status.warn)
            }
        }
    }

    /// The meta line's mono tags: reason (not on a digest card), about, asked.
    private var metaTags: [String] {
        QuestionsListModel.metaTags(for: question, in: document, today: today, calendar: calendar)
    }

    /// What VoiceOver reads after the question: the space, the passage and the meta line.
    private var bodySummary: String {
        let due = QuestionsListModel.dueLabel(for: question, today: today, calendar: calendar, locale: locale)
        let parts: [String?] = [question.space.map { "Space \(MeetingsCatalog.spaceLabel($0))" },
                                QuestionsListModel.passageText(question)]
            + metaTags.map(Optional.some)
            + [due?.text, QuestionsListModel.staleLine(for: question)]
        return parts.compactMap { $0 }.joined(separator: ". ")
    }

    /// The prototype's `.tag`: mono, 11 pt, quiet ink.
    private func tag(_ text: String) -> some View {
        Text(text)
            .font(DS.font(.caption, .mono, weight: .medium))
            .foregroundStyle(DS.Ink.p3)
    }

    private func questionText(size: DS.TextStyle) -> some View {
        Text(QuestionsListModel.questionText(question))
            .dsFont(size, .serif, weight: .medium)
            .foregroundStyle(DS.Ink.p1)
            .fixedSize(horizontal: false, vertical: true)
            .frame(maxWidth: .infinity, alignment: .leading)
    }

    // MARK: - Snoozed

    @ViewBuilder
    private var snoozedBody: some View {
        HStack(alignment: .top, spacing: 10) {
            questionText(size: .headline)
            if let space = question.space { SpaceChip(space: space) }
        }
        HStack(spacing: 10) {
            tag(QuestionsListModel.snoozedLine(for: question, today: today, calendar: calendar, locale: locale))
            Spacer(minLength: 0)
            Button(QuestionsListModel.askNow, action: onReopen)
                .buttonStyle(.ds(.secondary, size: .small))
                .disabled(busy)
                .accessibilityIdentifier(QuestionsListModel.askNowID(question.id))
        }
    }

    // MARK: - Waiting

    @ViewBuilder
    private var waitingBody: some View {
        HStack(alignment: .top, spacing: 10) {
            questionText(size: .headline)
            if let space = question.space { SpaceChip(space: space) }
            QuestionStamp(text: QuestionsListModel.stamp(for: question))
            Button(QuestionsListModel.undo, action: onReopen)
                .buttonStyle(.ds(.secondary, size: .small))
                .disabled(busy)
                .accessibilityIdentifier(QuestionsListModel.undoID(question.id))
                .help("Take the answer back: the question is open again")
        }
        if question.state == .answered, let text = question.answer?.text, !text.isEmpty {
            Text("\u{201C}\(text)\u{201D}")
                .dsFont(.headline, .serif)
                .italic()
                .foregroundStyle(DS.Ink.p1)
                .fixedSize(horizontal: false, vertical: true)
                .padding(.horizontal, 12)
                .padding(.vertical, 8)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(RoundedRectangle(cornerRadius: 8).fill(DS.Paper.sunk))
        }
    }
}

/// The prototype's `.stamp` on a waiting card, in the questions' cobalt (as `RowStamp` on an action item).
struct QuestionStamp: View {
    let text: String

    var body: some View {
        Text(text)
            .font(DS.font(.caption2, .mono, weight: .semibold))
            .tracking(0.9)
            .foregroundStyle(DS.Attention.you)
            .padding(.horizontal, 6)
            .padding(.vertical, 1)
            .overlay(RoundedRectangle(cornerRadius: 4).strokeBorder(DS.Attention.you, lineWidth: 1.5))
            .rotationEffect(.degrees(-3))
            .padding(.top, 2)
            .fixedSize()
    }
}
