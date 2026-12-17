import SwiftUI

/// One of Scout's questions on the Questions page, a row of its group's list surface (as `ActionItemRow` is
/// of a section's), in one of three looks:
///
/// - open: the cobalt dot, the question with its space, one line of the passage, then the meta line
///   (reason, "about #TAG", who asked and when, the due label, "open for a week") with the four quick
///   actions at its end: Answer (opens the answer bar), Ask me tomorrow, Let Scout decide, Don't ask
///   again. A click on the row's text opens the question's page (`onOpen`), which has the whole passage.
/// - snoozed: the question, "until Wed" and Ask now.
/// - waiting (faded): the question, the stamp and Undo, the answer quoted under it.
///
/// The quick actions are live buttons on every row, so Tab and VoiceOver reach them: this list has no
/// keyboard cursor, and it is short. They rest at .55 and come to full strength under the pointer, while
/// one has the keys and while the row's bar is open. Only the opacity changes, so nothing moves.
///
/// The row keeps no state but its hover and focus: the page owns the open bar, the drafts and the writes.
struct QuestionRow: View {
    enum Look { case open, snoozed, waiting }

    let question: Question
    let look: Look
    /// For the reason's label (the engine's table).
    let document: QuestionsDocument?
    /// There while this row's answer bar is open: what the bar needs (`QuestionAnswerSource`).
    var answerBar: QuestionAnswerSource? = nil
    /// A write on this question is running: its buttons are off.
    var busy = false
    /// Bumped to hand the keys back to the Answer button (the bar was closed with Escape).
    var focusAnswer = 0
    var onOpen: (String) -> Void = { _ in }
    /// Answer opens the bar, or closes it when it is open; the three others are writes.
    var onAction: (QuestionsListModel.QuickAction) -> Void = { _ in }
    /// Ask now (snoozed) and Undo (waiting): `.reopen`.
    var onReopen: () -> Void = {}

    @Environment(\.calendar) var calendar
    @Environment(\.locale) var locale
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    /// The page's today, for "3 days ago" and "by Fri".
    var today = Date()

    @State private var hovered = false
    @FocusState private var focusedAction: QuestionsListModel.QuickAction?

    /// The gap between the dot, the text column and the chevron, and the row's padding (`ActionItemRow`).
    static let columnGap: CGFloat = 14
    static let padding = EdgeInsets(top: 14, leading: 18, bottom: 14, trailing: 18)
    /// The quick actions at rest.
    static let restingOpacity = 0.55

    var body: some View {
        HStack(alignment: .top, spacing: Self.columnGap) {
            Circle()
                .fill(DS.Attention.you)
                .frame(width: 7, height: 7)
                // Level with the first line of the question.
                .padding(.top, 7)
                .opacity(look == .snoozed ? 0.45 : 1)
                .accessibilityHidden(true)
            switch look {
            case .open: openBody
            case .snoozed: snoozedBody
            case .waiting: waitingBody
            }
        }
        .padding(Self.padding)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(hovered && look == .open ? DS.Paper.hover : Color.clear)
        // The row's own line opens the page, as an action item's does; the buttons on it keep their clicks.
        .contentShape(Rectangle())
        .onTapGesture { if look == .open { onOpen(question.id) } }
        .onHover { hovered = $0 }
        .opacity(look == .waiting ? 0.7 : 1)
        .questionAnswerRow(question.id)
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier(QuestionsListModel.cardID(question.id))
    }

    // MARK: - Open

    @ViewBuilder
    private var openBody: some View {
        Group {
            if hasMeta {
                VStack(alignment: .leading, spacing: 7) {
                    openButton
                    HStack(alignment: .center, spacing: 12) {
                        meta
                            .frame(maxWidth: .infinity, alignment: .leading)
                            // The button above reads the line out (`bodySummary`).
                            .accessibilityHidden(true)
                        quickActions
                    }
                }
            } else {
                // A digest row has no meta line: the actions sit beside the text, not on a line of their own.
                HStack(alignment: .bottom, spacing: 12) {
                    openButton
                    quickActions
                }
            }
        }
        // The way in, drawn as an action item's chevron; the click is the row's.
        Text(verbatim: "›")
            .font(DS.font(.body))
            .foregroundStyle(DS.Ink.p3)
            .frame(width: 18, height: 22)
            .accessibilityHidden(true)
    }

    /// The question and its passage: a click opens the question's page.
    private var openButton: some View {
        // A real button, as the Daily Briefing's rows (`AskingBlock.row`): a tap gesture with hand-made
        // button traits could not be pressed by VoiceOver or the keyboard. No text selection here: the
        // page offers it.
        Button { onOpen(question.id) } label: {
            VStack(alignment: .leading, spacing: 3) {
                HStack(alignment: .top, spacing: 10) {
                    questionText
                    if let space = question.space { SpaceChip(space: space) }
                }
                if let passage = QuestionsListModel.passageText(question) {
                    Text(passage)
                        .font(DS.font(.label))
                        .foregroundStyle(DS.Ink.p2)
                        .lineLimit(1)
                        .truncationMode(.tail)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plainHit) // ds-guard: hit area: the row's own text opens the question
        .accessibilityLabel(QuestionsListModel.questionText(question))
        .accessibilityValue(bodySummary)
        .accessibilityIdentifier(QuestionsListModel.openID(question.id))
        .help("Open the question")
    }

    /// Whether the row has a meta line (a digest row has none).
    private var hasMeta: Bool {
        !metaTags.isEmpty || QuestionsListModel.staleLine(for: question) != nil
            || QuestionsListModel.dueLabel(for: question, today: today, calendar: calendar, locale: locale) != nil
    }

    /// The four quick actions, live on every row.
    private var quickActions: some View {
        let live = hovered || focusedAction != nil || answerBar != nil
        return HStack(spacing: 8) {
            // Ask me tomorrow, Let Scout decide, Don't ask again: icons, faded at rest, as "Scout is asking" draws
            // them. Opacity alone, so nothing moves on hover.
            HStack(spacing: QuickIconButton.spacing) {
                ForEach(QuestionsListModel.QuickAction.allCases.filter { $0 != .answer }, id: \.self) { action in
                    QuickIconButton(systemImage: action.systemImage,
                                    label: "\(action.title): \(QuestionsListModel.questionText(question))",
                                    help: action.help) { onAction(action) }
                        .focused($focusedAction, equals: action)
                        .accessibilityIdentifier(action.identifier(question.id))
                }
            }
            .opacity(live ? 1 : Self.restingOpacity)
            .animation(reduceMotion ? nil : .easeOut(duration: 0.12), value: live)
            // Answer: the titled chip "Scout is asking" has, a toggle inverted while its bar is open.
            Button(QuestionsListModel.QuickAction.answer.title) { onAction(.answer) }
                .buttonStyle(.dsChip(selected: answerBar != nil))
                .focused($focusedAction, equals: .answer)
                .help(QuestionsListModel.QuickAction.answer.help)
                .accessibilityLabel("\(QuestionsListModel.QuickAction.answer.title): \(QuestionsListModel.questionText(question))")
                .accessibilityValue(answerBar != nil ? "answer bar open" : "")
                .accessibilityIdentifier(QuestionsListModel.QuickAction.answer.identifier(question.id))
        }
        .disabled(busy)
        .fixedSize()
        .questionAnswerLauncher(question.id, source: answerBar)
        .onChange(of: focusAnswer) { _, _ in
            // A turn later: the bar's field must leave the window first.
            DispatchQueue.main.async { focusedAction = .answer }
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

    /// The meta line's mono tags: reason (not on a digest row), about, asked.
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

    /// The action items' meta tag (`ActionItemRow.metaTag`): mono, quiet ink.
    private func tag(_ text: String) -> some View {
        Text(text)
            .font(DS.font(.caption2, .mono, weight: .medium))
            .foregroundStyle(DS.Ink.p3)
    }

    private var questionText: some View {
        Text(QuestionsListModel.questionText(question))
            .dsFont(.headline, .serif, weight: .medium)
            .foregroundStyle(DS.Ink.p1)
            .multilineTextAlignment(.leading)
            .lineLimit(2)
            .fixedSize(horizontal: false, vertical: true)
            .frame(maxWidth: .infinity, alignment: .leading)
    }

    // MARK: - Snoozed

    @ViewBuilder
    private var snoozedBody: some View {
        VStack(alignment: .leading, spacing: 7) {
            HStack(alignment: .top, spacing: 10) {
                questionText
                if let space = question.space { SpaceChip(space: space) }
            }
            HStack(alignment: .center, spacing: 12) {
                tag(QuestionsListModel.snoozedLine(for: question, today: today, calendar: calendar, locale: locale))
                    .frame(maxWidth: .infinity, alignment: .leading)
                Button(QuestionsListModel.askNow, action: onReopen)
                    .buttonStyle(.ds(.secondary, size: .small))
                    .disabled(busy)
                    .accessibilityIdentifier(QuestionsListModel.askNowID(question.id))
                    .help("End the snooze: the question is open again")
            }
        }
    }

    // MARK: - Waiting

    @ViewBuilder
    private var waitingBody: some View {
        VStack(alignment: .leading, spacing: 7) {
            HStack(alignment: .top, spacing: 10) {
                questionText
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
                    .dsFont(.body, .serif)
                    .italic()
                    .foregroundStyle(DS.Ink.p1)
                    .fixedSize(horizontal: false, vertical: true)
                    .padding(.horizontal, 10)
                    .padding(.vertical, 6)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(RoundedRectangle(cornerRadius: 6).fill(DS.Paper.sunk))
            }
        }
    }
}

/// The prototype's `.stamp` on a waiting row, in the questions' cobalt (as `RowStamp` on an action item).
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
