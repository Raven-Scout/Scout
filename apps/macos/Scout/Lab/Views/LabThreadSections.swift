import SwiftUI

// The thread page's rows: a question, an experiment, a timeline entry and an
// evidence entry, plus the small pieces they share. `LabThreadView` lays them out.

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

/// One owner verb as a small button. With no action (a write is in flight) it
/// shows disabled.
struct LabVerbButton: View {
    let verb: LabVerb
    /// What VoiceOver reads: the verb and its target ("Veto E2").
    let accessibilityText: String
    let action: (() -> Void)?

    var body: some View {
        Button(verb.title) { action?() }
            .buttonStyle(.ds(.secondary, size: .small))
            .disabled(action == nil)
            .accessibilityLabel(accessibilityText)
    }
}

/// An open or closed question: its QID, its text, the experiments aimed at it,
/// Scout's reply count and its comments.
struct LabQuestionRow: View {
    let question: LabQuestion
    let experimentIDs: [String]
    /// The thread's status, for the comments' waiting line.
    let threadStatus: String
    /// A write is in flight: the composer's Send waits.
    var writing: Bool = false
    /// Writes a comment on this question; nil shows no composer.
    var onComment: ((String) async -> Bool)? = nil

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
                ForEach(experimentIDs, id: \.self) { eid in
                    Text("⚗ \(eid)")
                        .font(DS.font(.caption, .mono))
                        .foregroundStyle(DS.Ink.p2)
                        .accessibilityLabel("Experiment \(eid)")
                }
                let replies = LabThreadModel.replyCount(question.comments)
                if replies > 0 {
                    Text("💬 \(replies)")
                        .font(DS.font(.caption, .mono))
                        .foregroundStyle(DS.Ink.p2)
                        .accessibilityLabel("\(replies) repl\(replies == 1 ? "y" : "ies") from Scout")
                }
            }
            if question.status != "open" {
                closedLine
            }
            LabCommentList(comments: question.comments, status: threadStatus)
            if let onComment {
                LabCommentComposer(target: .question(question.qid), writing: writing, onSubmit: onComment)
            }
        }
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
    /// A write is in flight: the composer's Send waits.
    var writing: Bool = false
    /// Writes a comment on this experiment. When set, its composer takes the place of
    /// the Comment button.
    var onComment: ((String) async -> Bool)? = nil

    private var buttons: [LabVerb] {
        onComment == nil ? actions : actions.filter { $0 != .comment }
    }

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
                ForEach(buttons, id: \.title) { verb in
                    LabVerbButton(
                        verb: verb,
                        accessibilityText: verb == .comment ? "Comment on \(experiment.eid)" : "\(verb.title) \(experiment.eid)",
                        action: onAction.map { act in { act(verb) } })
                }
            }
            LabCommentList(comments: experiment.comments, status: threadStatus)
            if let onComment, actions.contains(.comment) {
                LabCommentComposer(target: .experiment(experiment.eid), writing: writing, onSubmit: onComment)
            }
        }
    }
}

/// One finished result in "Latest results": its day, label, verdict and headline. With a
/// `ref` the label opens that note in the Knowledge Base.
struct LabFeedRow: View {
    let item: LabFeedItem
    let now: Date
    let open: (String) -> Void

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
            Text(LabListModel.relativeDay(item.date, now: now) ?? LabThreadCopy.undated)
                .font(DS.font(.caption, .mono))
                .foregroundStyle(DS.Ink.p4)
                .frame(minWidth: 84, alignment: .leading)
            VStack(alignment: .leading, spacing: 4) {
                HStack(alignment: .firstTextBaseline, spacing: 6) {
                    label
                    if let verdict = item.verdict {
                        DSPill(verdict, tone: Self.tone(for: verdict))
                    }
                }
                InlineMarkdownText(item.headline)
                    .font(DS.font(.label))
                    .foregroundStyle(DS.Ink.p2)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
    }

    @ViewBuilder
    private var label: some View {
        let text = LabThreadModel.feedLabel(item)
        if let ref = item.ref {
            Button(text) { open(LabThreadModel.noteName(ref)) }
                .buttonStyle(.ds(.link, size: .small))
                .accessibilityLabel("Open \(text) in the Knowledge Base")
        } else {
            Text(text)
                .font(DS.font(.body, weight: .medium))
                .foregroundStyle(DS.Ink.p1)
                .fixedSize(horizontal: false, vertical: true)
        }
    }
}

/// One running item in "Latest results": the running marker, its title and `started <day>`.
struct LabRunningRow: View {
    let item: LabRunningItem
    let open: (String) -> Void

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 10) {
            DSPill(LabThreadCopy.running, tone: .info)
                .frame(minWidth: 84, alignment: .leading)
            if let ref = item.ref {
                Button("\(item.id) · \(item.title)") { open(LabThreadModel.noteName(ref)) }
                    .buttonStyle(.ds(.link, size: .small))
                    .accessibilityLabel("Open \(item.title) in the Knowledge Base")
            } else {
                Text("\(item.id) · \(item.title)")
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

/// One timeline entry: its stamp and "<tag> — <first bullet>".
struct LabTimelineRow: View {
    let entry: LabTimelineEntry

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 10) {
            Text(LabThreadModel.stampText(entry.stamp))
                .font(DS.font(.caption, .mono))
                .foregroundStyle(DS.Ink.p4)
                .frame(minWidth: 84, alignment: .leading)
            InlineMarkdownText(LabThreadModel.timelineLine(entry))
                .font(DS.font(.label))
                .foregroundStyle(DS.Ink.p2)
                .fixedSize(horizontal: false, vertical: true)
        }
    }
}

/// One evidence entry: the note, which opens in the Knowledge Base, and why it counts.
struct LabEvidenceRow: View {
    let evidence: LabEvidence
    let open: () -> Void

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 6) {
            Button(evidence.target, action: open)
                .buttonStyle(.ds(.link, size: .small))
                .accessibilityLabel("Open \(evidence.target) in the Knowledge Base")
            Text("— \(evidence.why)")
                .font(DS.font(.label))
                .foregroundStyle(DS.Ink.p3)
                .fixedSize(horizontal: false, vertical: true)
        }
    }
}
