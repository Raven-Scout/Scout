import SwiftUI

// The thread page's rows: a question, an experiment, an entry of "What changed" and a
// source, plus the small pieces they share. `LabThreadView` lays them out.

/// A section's heading on the thread page.
struct LabSectionHeading: View {
    let title: String

    init(_ title: String) { self.title = title }

    var body: some View {
        Text(title)
            .font(DS.font(.label, weight: .semibold))
            .foregroundStyle(DS.Ink.p2)
            .accessibilityAddTraits(.isHeader)
    }
}

/// A ▸/▾ disclosure header, like the list's group headers.
struct LabDisclosure: View {
    let title: String
    @Binding var isOpen: Bool

    var body: some View {
        Button {
            withMotion(.easeInOut(duration: 0.15)) { isOpen.toggle() }
        } label: {
            HStack(spacing: 6) {
                Image(systemName: isOpen ? "chevron.down" : "chevron.right")
                    .font(DS.font(.caption2, weight: .semibold))
                Text(title)
                    .font(DS.font(.caption, weight: .semibold))
                Spacer(minLength: 0)
            }
            .foregroundStyle(DS.Ink.p3)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plainHit) // ds-guard: hit area — a disclosure header, like the list's group headers
        .accessibilityLabel(title)
        .accessibilityValue(isOpen ? "expanded" : "collapsed")
    }
}

/// "Technical details": the engine's own words, closed until asked for. Used wherever the
/// Lab says something went wrong in plain words and the exact text may still help.
struct LabTechnicalDetails: View {
    static let title = "Technical details"

    let lines: [String]
    /// A lesser action that belongs with the details (open the file, say).
    var action: ProblemAction? = nil
    @State private var isOpen = false

    var body: some View {
        if !lines.isEmpty {
            VStack(alignment: .leading, spacing: 4) {
                LabDisclosure(title: Self.title, isOpen: $isOpen)
                if isOpen {
                    ForEach(Array(lines.enumerated()), id: \.offset) { _, line in
                        Text(line)
                            .font(DS.font(.label, .mono))
                            .foregroundStyle(DS.Ink.p2)
                            .fixedSize(horizontal: false, vertical: true)
                            .textSelection(.enabled)
                    }
                    if let action {
                        DSBannerActions(actions: [action])
                    }
                }
            }
        }
    }
}

/// One owner verb as a small button. With no action (a write is in flight) it
/// shows disabled.
struct LabVerbButton: View {
    let verb: LabVerb
    /// What VoiceOver reads: the verb and its target ("Veto E2").
    let accessibilityText: String
    /// Drawn as the primary button (Approve on a proposal).
    var prominent: Bool = false
    let action: (() -> Void)?

    var body: some View {
        Button(verb.title) { action?() }
            .buttonStyle(.ds(prominent ? .primary : .secondary, size: .small))
            .disabled(action == nil)
            .accessibilityLabel(accessibilityText)
    }
}

/// "What Scout believes now" as paragraphs and list items (`LabThreadModel.blocks`).
struct LabTextBlocksView: View {
    let blocks: [LabTextBlock]
    /// The thread's short standing, set apart from the longer understanding under it.
    var emphasis = false

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            ForEach(Array(blocks.enumerated()), id: \.offset) { _, block in
                switch block {
                case .paragraph(let text):
                    line(text)
                case .bullet(let text):
                    HStack(alignment: .firstTextBaseline, spacing: 8) {
                        Text("•")
                            .foregroundStyle(DS.Ink.p3)
                            .accessibilityHidden(true)
                        line(text)
                    }
                    .padding(.leading, 4)
                case .numbered(let marker, let text):
                    HStack(alignment: .firstTextBaseline, spacing: 8) {
                        Text(marker)
                            .font(DS.font(.label))
                            .foregroundStyle(DS.Ink.p3)
                            .monospacedDigit()
                        line(text)
                    }
                    .padding(.leading, 4)
                }
            }
        }
    }

    private func line(_ text: String) -> some View {
        InlineMarkdownText(text)
            .dsFont(emphasis ? .headline : .body, .serif)
            .foregroundStyle(emphasis ? DS.Ink.p1 : DS.Ink.p2)
            .lineSpacing(2)
            .fixedSize(horizontal: false, vertical: true)
            .textSelection(.enabled)
    }
}

/// An open or closed question: its QID, its text, the experiments aimed at it, Scout's
/// replies and the comments on it. Comments are written in the thread's one composer.
struct LabQuestionRow: View {
    let question: LabQuestion
    let experimentIDs: [String]
    /// The thread's status, for the comments' waiting line.
    let threadStatus: String

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                Text(question.qid)
                    .font(DS.font(.caption, .mono, weight: .medium))
                    .foregroundStyle(DS.Ink.p3)
                InlineMarkdownText(question.text)
                    .font(DS.font(.body))
                    .foregroundStyle(DS.Ink.p1)
                    .fixedSize(horizontal: false, vertical: true)
                Spacer(minLength: 4)
            }
            let marks = LabQuestionRow.marks(experimentIDs: experimentIDs,
                                             replies: LabThreadModel.replyCount(question.comments))
            if !marks.isEmpty {
                Text(marks)
                    .font(DS.font(.caption))
                    .foregroundStyle(DS.Ink.p3)
            }
            if question.status != "open" {
                closedLine
            }
            LabCommentList(comments: question.comments, status: threadStatus)
        }
    }

    /// "experiment E2 · 1 reply from Scout": what used to be marks, in words.
    nonisolated static func marks(experimentIDs: [String], replies: Int) -> String {
        var parts: [String] = []
        if !experimentIDs.isEmpty {
            parts.append("experiment\(experimentIDs.count == 1 ? "" : "s") " + experimentIDs.joined(separator: ", "))
        }
        if replies > 0 { parts.append("\(replies) repl\(replies == 1 ? "y" : "ies") from Scout") }
        return parts.joined(separator: " · ")
    }

    /// "answered 2026-11-20 — no: it missed …" for an answered or dropped question.
    private var closedLine: some View {
        InlineMarkdownText(LabThreadModel.closedQuestionLine(question))
            .font(DS.font(.caption))
            .foregroundStyle(DS.Ink.p3)
            .fixedSize(horizontal: false, vertical: true)
    }
}

/// An experiment: its EID and title, what it is doing, its actions and comments.
struct LabExperimentRow: View {
    let experiment: LabExperiment
    let line: String
    /// "cap $1.00 · targets Q3" (`LabThreadModel.experimentTerms`), under the line.
    var terms: String? = nil
    let actions: [LabVerb]
    let onAction: ((LabVerb) -> Void)?
    /// The thread's status, for the comments' waiting line.
    let threadStatus: String

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                Text(experiment.eid)
                    .font(DS.font(.caption, .mono, weight: .medium))
                    .foregroundStyle(DS.Ink.p3)
                Text(experiment.title)
                    .font(DS.font(.body, weight: .medium))
                    .foregroundStyle(DS.Ink.p1)
                    .fixedSize(horizontal: false, vertical: true)
            }
            Text(line)
                .font(DS.font(.caption))
                .foregroundStyle(DS.Ink.p3)
                .fixedSize(horizontal: false, vertical: true)
            if let terms {
                Text(terms)
                    .font(DS.font(.caption))
                    .foregroundStyle(DS.Ink.p3)
                    .fixedSize(horizontal: false, vertical: true)
            }
            HStack(spacing: 6) {
                ForEach(actions, id: \.title) { verb in
                    LabVerbButton(
                        verb: verb,
                        accessibilityText: "\(verb.title) \(experiment.eid)",
                        action: onAction.map { act in { act(verb) } })
                }
            }
            LabCommentList(comments: experiment.comments, status: threadStatus)
        }
    }
}

/// One entry of "What changed": its day, what happened, a verdict when it has one, and what
/// it found. With a `ref` the label opens that note in the Knowledge Base. An entry with more
/// to read than its short words opens in place, by a click on them or "Show more".
struct LabChangeRow: View {
    let line: LabChangeLine
    let now: Date
    let open: (String) -> Void
    @State private var isOpen: Bool

    /// `isOpen` is for tests, which render an entry already opened.
    init(line: LabChangeLine, now: Date, isOpen: Bool = false, open: @escaping (String) -> Void) {
        self.line = line
        self.now = now
        self.open = open
        _isOpen = State(initialValue: isOpen)
    }

    private var shownLabel: String { isOpen ? line.full?.label ?? line.label : line.label }
    private var shownHeadline: String? { isOpen ? line.full?.headline ?? line.headline : line.headline }

    /// A verdict pill's tone, here and on the findings pane.
    nonisolated static func tone(for verdict: String?) -> DS.PillTone {
        switch verdict {
        case "PASS": return .ok
        case "FAIL", "KILL": return .err
        case "MIXED": return .warn
        default: return .neutral
        }
    }

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 10) {
            Text(LabListModel.relativeDay(line.date, now: now) ?? LabThreadCopy.undated)
                .font(DS.font(.caption, .mono))
                .foregroundStyle(DS.Ink.p4)
                .frame(minWidth: 84, alignment: .leading)
            VStack(alignment: .leading, spacing: 4) {
                HStack(alignment: .firstTextBaseline, spacing: 6) {
                    label
                    if let verdict = line.verdict {
                        DSPill(verdict, tone: Self.tone(for: verdict))
                    }
                }
                if let headline = shownHeadline {
                    let text = InlineMarkdownText(headline)
                        .font(DS.font(.label))
                        .foregroundStyle(DS.Ink.p2)
                        .fixedSize(horizontal: false, vertical: true)
                    // Selecting text takes the click, so shortened words open on one instead.
                    if line.full != nil, !isOpen {
                        text
                            .contentShape(Rectangle())
                            .onTapGesture(perform: toggle)
                    } else {
                        text.textSelection(.enabled)
                    }
                }
                if line.full != nil {
                    Button(isOpen ? LabThreadCopy.showLess : LabThreadCopy.showMore, action: toggle)
                        .buttonStyle(.ds(.link, size: .small))
                        .accessibilityLabel("\(isOpen ? LabThreadCopy.showLess : LabThreadCopy.showMore): \(line.label)")
                }
            }
        }
    }

    @ViewBuilder
    private var label: some View {
        if let ref = line.ref {
            Button(line.label) { open(LabThreadModel.noteName(ref)) }
                .buttonStyle(.ds(.link, size: .small))
                .accessibilityLabel("Open \(line.label) in the Knowledge Base")
        } else {
            InlineMarkdownText(shownLabel)
                .font(DS.font(.body, weight: .medium))
                .foregroundStyle(DS.Ink.p1)
                .fixedSize(horizontal: false, vertical: true)
                // Only while it has more to show: once open, a click is for the links in it.
                .gesture(TapGesture().onEnded(toggle), including: line.full != nil && !isOpen ? .all : .subviews)
        }
    }

    private func toggle() {
        withMotion(.easeInOut(duration: 0.15)) { isOpen.toggle() }
    }
}

/// One running item in "What changed": the running marker, what it is and `started <day>`.
struct LabRunningRow: View {
    let item: LabRunningItem
    let open: (String) -> Void

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 10) {
            DSPill(LabThreadCopy.running, tone: .info)
                .frame(minWidth: 84, alignment: .leading)
            let label = LabThreadModel.runningLabel(item)
            if let ref = item.ref {
                Button(label) { open(LabThreadModel.noteName(ref)) }
                    .buttonStyle(.ds(.link, size: .small))
                    .accessibilityLabel("Open \(item.title) in the Knowledge Base")
            } else {
                Text(label)
                    .font(DS.font(.body, weight: .medium))
                    .foregroundStyle(DS.Ink.p1)
                    .fixedSize(horizontal: false, vertical: true)
            }
            Text(LabThreadModel.startedLine(item.since))
                .font(DS.font(.caption))
                .foregroundStyle(DS.Ink.p3)
                .fixedSize()  // a long title wraps; "started Nov 21" never squeezes
        }
    }
}

/// One source: the note by a readable name, which opens it in the Knowledge Base, and why
/// it counts.
struct LabSourceRow: View {
    let evidence: LabEvidence
    let open: () -> Void

    var body: some View {
        let name = LabThreadModel.sourceName(evidence.target)
        VStack(alignment: .leading, spacing: 2) {
            Button(name, action: open)
                .buttonStyle(.ds(.link, size: .small))
                .accessibilityLabel("Open \(name) in the Knowledge Base")
                .help(evidence.target)
            if !evidence.why.trimmingCharacters(in: .whitespaces).isEmpty {
                InlineMarkdownText(evidence.why)
                    .font(DS.font(.label))
                    .foregroundStyle(DS.Ink.p3)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
    }
}
