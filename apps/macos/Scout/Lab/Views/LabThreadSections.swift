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

/// A link button's title that may wrap: its lines start together. The button style centres
/// them, which suits a filled button.
private struct LabLinkTitle: View {
    let title: String

    init(_ title: String) { self.title = title }

    var body: some View {
        Text(title).multilineTextAlignment(.leading)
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
/// it found, then links to the notes behind it. With a `ref` the label opens that note.
struct LabChangeRow: View {
    let line: LabChangeLine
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
                if let headline = line.headline {
                    InlineMarkdownText(headline)
                        .font(DS.font(.label))
                        .foregroundStyle(DS.Ink.p2)
                        .fixedSize(horizontal: false, vertical: true)
                        .textSelection(.enabled)
                }
                if !line.refs.isEmpty { reading }
            }
        }
    }

    /// "Read:" and the notes behind the entry, each by its title.
    private var reading: some View {
        FlowLayout(spacing: 8, lineSpacing: 4) {
            Text(LabListCopy.read)
                .font(DS.font(.label))
                .foregroundStyle(DS.Ink.p3)
            ForEach(Array(line.refs.enumerated()), id: \.offset) { _, ref in
                let title = PlainText.strippingInlineMarkdown(ref.title)
                Button { open(ref.path) } label: { LabLinkTitle(title) }
                    .buttonStyle(.ds(.link, size: .small))
                    .accessibilityLabel("Open \(title)")
            }
        }
    }

    @ViewBuilder
    private var label: some View {
        if let ref = line.ref {
            Button { open(ref) } label: { LabLinkTitle(line.label) }
                .buttonStyle(.ds(.link, size: .small))
                .accessibilityLabel("Open \(line.label)")
        } else {
            InlineMarkdownText(line.label)
                .font(DS.font(.body, weight: .medium))
                .foregroundStyle(DS.Ink.p1)
                .fixedSize(horizontal: false, vertical: true)
        }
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
                Button { open(ref) } label: { LabLinkTitle(label) }
                    .buttonStyle(.ds(.link, size: .small))
                    .accessibilityLabel("Open \(item.title)")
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

/// One source: the note by its title (else a readable name), which opens it, the day it is
/// as of, and why it counts. A name the engine found no one note for is plain text, unless it
/// is a vault file outside the notes, such as a day's action items.
struct LabSourceRow: View {
    let evidence: LabEvidence
    let now: Date
    /// Whether a name is a vault file's and no note's (`KBIndex.namesOnlyAVaultFile`).
    var isVaultFile: (String) -> Bool = { _ in false }
    let open: (String) -> Void

    var body: some View {
        let name = PlainText.strippingInlineMarkdown(evidence.title ?? LabThreadModel.sourceName(evidence.target))
        VStack(alignment: .leading, spacing: 2) {
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                if let link = evidence.link ?? (isVaultFile(evidence.target) ? evidence.target : nil) {
                    Button { open(link) } label: { LabLinkTitle(name) }
                        .buttonStyle(.ds(.link, size: .small))
                        .accessibilityLabel("Open \(name)")
                        .help(evidence.target)
                } else {
                    Text(name)
                        .font(DS.font(.label))
                        .foregroundStyle(DS.Ink.p2)
                        .help(evidence.target)
                }
                if let day = LabListModel.relativeDay(evidence.asOf, now: now) {
                    Text(day)
                        .font(DS.font(.caption))
                        .foregroundStyle(DS.Ink.p4)
                        .fixedSize()
                }
            }
            if !evidence.why.trimmingCharacters(in: .whitespaces).isEmpty {
                InlineMarkdownText(evidence.why)
                    .font(DS.font(.label))
                    .foregroundStyle(DS.Ink.p3)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
    }
}
