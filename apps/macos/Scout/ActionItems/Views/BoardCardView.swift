import SwiftUI

/// A compact, read-only card on the Action Items board (issue #15). Shows the
/// task's short prefix, subject, and a footer of status/source affordances.
/// It writes nothing itself: with `onOpen` a click on the card (or its title, a
/// button for the keyboard and VoiceOver) opens the action item page, where it
/// can be acted on. Its own action is Launch Claude (#52), which only reads the task.
struct BoardCardView: View {
    let task: ActionTask
    let kind: ActionSection.Kind
    let scoutDirectory: URL
    /// Display options from the profile (#52). Defaults draw today's card.
    var density: ActionItemsDisplay.Density = .comfortable
    var fields = ActionItemsDisplay.Fields()
    /// Opens the action item's page. `nil`: the card does not open.
    var onOpen: (() -> Void)?

    @Environment(\.actionItemDayFile) private var dayFile
    @State private var launchError: String?
    @Environment(\.openKBNote) private var openKBNote

    /// Same rule as the list card's action row: Launch Claude on open tasks only.
    static func showsLaunchMenu(for task: ActionTask) -> Bool { !task.done }

    private var effectiveKind: ActionSection.Kind { task.snoozedFromKind ?? kind }

    var body: some View {
        let card = VStack(alignment: .leading, spacing: 8) {
            header
            title
            footer
                .textSelection(.enabled)
            if let launchError {
                Text(launchError)
                    .font(DS.font(.caption))
                    .foregroundStyle(DS.Status.err)
                    .fixedSize(horizontal: false, vertical: true)
                    .textSelection(.enabled)
            }
        }
        .editorialCard(padding: density == .compact ? 8 : 12,
                       accentBar: DS.priorityColor(effectiveKind).opacity(task.done ? 0.5 : 1))
        if let onOpen {
            // A click anywhere on the card opens it; the launch menu and the references keep their own clicks.
            card
                .contentShape(Rectangle())
                .onTapGesture(perform: onOpen)
        } else {
            card
        }
    }

    private var subject: some View {
        InlineMarkdownText(task.subject)
            .dsFont(.body, .serif, weight: .medium)
            .foregroundStyle(task.done ? DS.Ink.p3 : DS.Ink.p1)
            .strikethrough(task.done, color: DS.Ink.decorative)
            .lineLimit(density == .compact ? 2 : 3)
            .fixedSize(horizontal: false, vertical: true)
            .frame(maxWidth: .infinity, alignment: .leading)
    }

    /// With `onOpen`, the title is the card's button, so the keyboard and VoiceOver can open it; without, it
    /// is selectable text.
    @ViewBuilder
    private var title: some View {
        if let onOpen {
            Button(action: onOpen) { subject.contentShape(Rectangle()) }
                .buttonStyle(.plainHit)
                .help("Open the action item page")
                .accessibilityLabel("Open action item: \(task.plainSubject)")
        } else {
            subject.textSelection(.enabled)
        }
    }

    private var header: some View {
        HStack(spacing: 6) {
            if let prefix = task.shortPrefix {
                Text("#\(prefix)")
                    .font(DS.font(.caption2, .mono, weight: .medium))
                    .foregroundStyle(DS.Ink.p4)
                    .textSelection(.enabled)
            }
            Spacer(minLength: 0)
            if Self.showsLaunchMenu(for: task) {
                LaunchClaudeMenu(task: task, scoutDirectory: scoutDirectory, dayFile: dayFile,
                                 style: .icon, launchError: $launchError)
            }
            if task.done {
                Image(systemName: "checkmark.circle.fill")
                    .imageScale(.small)
                    .foregroundStyle(DS.Status.ok)
            } else if fields.snooze, task.snoozedUntil != nil {
                Image(systemName: "moon.zzz.fill")
                    .imageScale(.small)
                    .foregroundStyle(DS.Ink.p4)
            }
        }
    }

    @ViewBuilder
    private var footer: some View {
        let links = fields.refs ? task.deepLinks : []
        let commentCount = fields.comments ? task.comments.count : 0
        if !links.isEmpty || commentCount > 0 {
            HStack(spacing: 8) {
                ForEach(links) { link in
                    linkView(link)
                }
                if commentCount > 0 {
                    HStack(spacing: 3) {
                        Image(systemName: "text.bubble")
                            .imageScale(.small)
                        Text("\(commentCount)")
                    }
                    .accessibilityLabel("\(commentCount) comments")
                }
            }
            .font(DS.font(.caption2, .mono))
            .foregroundStyle(DS.Ink.p3)
        }
    }

    /// A reference that opens: a note on the Daily Briefing's page stack, an
    /// external link in its app (audit #49: they were plain text). A ref with
    /// nowhere to go stays text.
    @ViewBuilder
    private func linkView(_ link: TaskDeepLink) -> some View {
        let label = HStack(spacing: 3) {
            Image(systemName: linkGlyph(link))
                .imageScale(.small)
                .accessibilityHidden(true)
            Text(link.displayLabel)
                .lineLimit(1)
        }
        if case .entity(let target, _) = link, let openKBNote {
            Button { openKBNote(target) } label: { label.underline(pattern: .dot) }
                .buttonStyle(.plainHit)
                .help("Open \(link.displayLabel)")
                .accessibilityLabel("Open \(link.displayLabel)")
        } else if let url = link.openURL {
            Button { NSWorkspace.shared.open(url) } label: { label.underline(pattern: .dot) }
                .buttonStyle(.plainHit)
                .help(url.absoluteString)
                .accessibilityLabel("Open \(link.displayLabel)")
        } else {
            label
        }
    }

    private func linkGlyph(_ link: TaskDeepLink) -> String {
        switch link {
        case .linear:      return "circle.grid.2x2"
        case .githubPR:    return "arrow.triangle.pull"
        case .slackThread: return "bubble.left.and.bubble.right"
        case .entity:      return "doc.text"
        case .crossRef:    return "number.square"
        case .plainRef:    return "tag"
        }
    }
}
