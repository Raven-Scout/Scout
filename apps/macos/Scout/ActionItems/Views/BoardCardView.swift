import SwiftUI

/// A card on the Action Items board (issue #15): the title, one date (snoozed
/// until, planned for, or carried since) and the same reference chips a List
/// row has. It writes nothing itself: a click on the card, or its title for
/// the keyboard and VoiceOver, opens the item's details (`onOpen`), where it is
/// marked done, snoozed or commented on. A sub-task is a light row under its
/// parent's card, as in the List.
struct BoardCardView: View {
    let task: ActionTask
    let kind: ActionSection.Kind
    /// Display options from the profile (#52). Defaults draw today's card.
    var density: ActionItemsDisplay.Density = .comfortable
    var fields = ActionItemsDisplay.Fields()
    /// Opens the item's details. `nil`: the card does not open.
    var onOpen: (() -> Void)?

    @State private var hovering = false

    private var effectiveKind: ActionSection.Kind { task.snoozedFromKind ?? kind }

    var body: some View {
        if task.indentLevel > 0 {
            subtaskRow
        } else if let onOpen {
            // A click anywhere on the card opens it; the references keep
            // their own clicks.
            card
                .dsCardHovered(hovering)
                .contentShape(Rectangle())
                .onTapGesture(perform: onOpen)
                .onKeyWindowHover { hovering = $0 }
        } else {
            card
        }
    }

    private var card: some View {
        VStack(alignment: .leading, spacing: density == .compact ? 4 : 6) {
            title
            footer
        }
        .editorialCard(padding: density == .compact ? 8 : 12,
                       accentBar: DS.priorityColor(effectiveKind).opacity(task.done ? 0.5 : 1))
    }

    /// With `onOpen`, the title is the card's button, so the keyboard and
    /// VoiceOver can open it too.
    @ViewBuilder
    private var title: some View {
        if let onOpen {
            Button(action: onOpen) { subject.contentShape(Rectangle()) }
                .buttonStyle(.plainHit)
                .help(task.plainSubject)
                .accessibilityLabel("Open action item: \(task.plainSubject)")
        } else {
            subject
        }
    }

    private var subject: some View {
        InlineMarkdownText(task.subject)
            .dsFont(.body, .serif, weight: .medium)
            .foregroundStyle(task.done ? DS.Ink.p3 : DS.Ink.p1)
            .strikethrough(task.done, color: DS.Ink.decorative)
            .multilineTextAlignment(.leading)
            .lineLimit(density == .compact ? 2 : 3)
            .truncationMode(.tail)
            .fixedSize(horizontal: false, vertical: true)
            .frame(maxWidth: .infinity, alignment: .leading)
    }

    private var subtaskRow: some View {
        HStack(alignment: .firstTextBaseline, spacing: 6) {
            Circle()
                .fill(DS.priorityColor(effectiveKind))
                .frame(width: 5, height: 5)
                .opacity(task.done ? 0.5 : 0.8)
                .alignmentGuide(.firstTextBaseline) { d in d[VerticalAlignment.center] + 4 }
            InlineMarkdownText(task.subject)
                .dsFont(.label, .serif)
                .foregroundStyle(task.done ? DS.Ink.p3 : DS.Ink.p2)
                .strikethrough(task.done, color: DS.Ink.decorative)
                .lineLimit(2)
                .fixedSize(horizontal: false, vertical: true)
                .frame(maxWidth: .infinity, alignment: .leading)
                .help(task.plainSubject)
        }
        .padding(.leading, 12)
    }

    // MARK: - Date and references

    /// The one date a card shows.
    enum DateLine: Equatable {
        case snoozed(String)
        case planned(String)
        case carried(String)
    }

    /// Where the List's closed row puts it at the end of the title: the snooze
    /// date, else the planned time, else since when the item is carried. What
    /// the profile hides there is hidden here.
    static func dateLine(_ task: ActionTask, fields: ActionItemsDisplay.Fields, today: Date = Date()) -> DateLine? {
        switch TaskCardView.trailingStatus(task, fields: fields, today: today) {
        case .snoozed(let until): return .snoozed("until \(TaskCardView.dateShort(until))")
        case .plan(let label):    return .planned(label)
        case .done, .none:        return task.carriedInFrom.map { .carried("carried \(TaskCardView.dateShort($0))") }
        }
    }

    /// The List's chips without the carried one, which is the card's date.
    static func chips(for task: ActionTask, fields: ActionItemsDisplay.Fields) -> [TaskChip] {
        var chips = fields.refs ? TaskChip.chips(for: task) : []
        if fields.comments, !task.comments.isEmpty {
            chips.append(TaskChip(glyph: .comments, label: "\(task.comments.count)"))
        }
        return chips
    }

    @ViewBuilder
    private var footer: some View {
        let date = Self.dateLine(task, fields: fields)
        let chips = Self.chips(for: task, fields: fields)
        if date != nil || !chips.isEmpty {
            FlowLayout(spacing: 6, lineSpacing: 5) {
                if let date { dateView(date) }
                ForEach(chips) { TaskChipView(chip: $0) }
            }
            // A long note name is cut inside its column, not wrapped in its chip.
            .lineLimit(1)
        }
    }

    private func dateView(_ date: DateLine) -> some View {
        HStack(spacing: 3) {
            switch date {
            case .snoozed(let text):
                Image(systemName: "moon.zzz.fill").imageScale(.small).accessibilityLabel("Snoozed")
                Text(text)
            case .planned(let text):
                Image(systemName: "clock").imageScale(.small).accessibilityLabel("Planned")
                Text(text).help(TaskCardView.planChipHelp(task.plan))
            case .carried(let text):
                Text(text)
            }
        }
        .font(DS.font(.caption))
        .foregroundStyle(DS.Ink.p3)
        .padding(.vertical, 2)
    }
}
