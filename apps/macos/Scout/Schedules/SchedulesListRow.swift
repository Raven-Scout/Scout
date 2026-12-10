import SwiftUI

/// One schedule in `SchedulesList`: when it runs, its name, a few words on
/// what the run does, and a short note (a countdown on the next run, the days
/// on a later one). The list owns selection; this only draws it.
struct SchedulesListRow: View {
    let row: SchedulesAgenda.Row
    /// A schedule being added, not saved yet.
    var isNew = false
    /// The run that starts soonest.
    var isNext = false
    var isSelected = false
    var note: String? = nil
    var layout = SchedulesRowLayout(available: 900)

    /// What a schedule is called until it is saved under its own name.
    static let newScheduleName = "New schedule"

    private var slot: Slot { row.slot }
    private var name: String { isNew ? Self.newScheduleName : slot.displayName }
    private var time: String { SchedulesAgenda.clock(for: row) }
    private var what: String { SchedulesAgenda.what(slot.type) }

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: SchedulesRowLayout.spacing) {
            nextMark
            Text(time)
                .font(DS.font(.headline, .mono, weight: isNext ? .semibold : .regular))
                .foregroundStyle(DS.Ink.p1)
                .lineLimit(1)
                .minimumScaleFactor(0.8)
                .frame(width: layout.time, alignment: .leading)
            nameCell
            if layout.showsDescription {
                Text(what)
                    .font(DS.font(.body))
                    .foregroundStyle(DS.Ink.p3)
                    .lineLimit(1)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
            Text(note ?? "")
                .font(DS.font(.caption))
                .foregroundStyle(isNext ? DS.Ink.p1 : DS.Ink.p3)
                .lineLimit(1)
                .minimumScaleFactor(0.85)
                .frame(width: layout.note, alignment: .trailing)
        }
        .padding(.vertical, 9)
        .padding(.horizontal, SchedulesRowLayout.hPadding)
        .background(isSelected ? DS.Paper.raised : Color.clear)
        .overlay(alignment: .leading) {
            if isSelected {
                Rectangle()
                    .fill(DS.Accent.fill)
                    .frame(width: 2)
            }
        }
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(Self.accessibilityLabel(name: name, time: time, what: what, note: note, isNext: isNext,
                                                    weekdays: slot.weekdays))
    }

    /// A small mark ahead of the next run; the same width when there is none,
    /// so every row's time lines up.
    private var nextMark: some View {
        Image(systemName: "arrowtriangle.right.fill")
            .font(DS.font(.micro))
            .foregroundStyle(DS.Ink.p1)
            .opacity(isNext ? 1 : 0)
            .frame(width: SchedulesRowLayout.marker)
            .accessibilityHidden(true)
    }

    @ViewBuilder
    private var nameCell: some View {
        let cell = HStack(spacing: 6) {
            Text(name)
                .font(DS.font(.body, weight: isNext ? .semibold : .regular))
                .foregroundStyle(DS.Ink.p1)
                .lineLimit(1)
                .truncationMode(.tail)
            if let model = slot.model {
                SlotModelTag(model: model)
            }
        }
        if layout.showsDescription {
            cell.frame(width: layout.name, alignment: .leading)
        } else {
            cell.frame(maxWidth: .infinity, alignment: .leading)
        }
    }

    /// What VoiceOver reads for a row: the name and time first, then that it
    /// is next, what the run does, the note, and the days it runs.
    nonisolated static func accessibilityLabel(name: String, time: String, what: String, note: String?, isNext: Bool,
                                               weekdays: [String]) -> String {
        var parts = [name, time]
        if isNext { parts.append("next") }
        if !what.isEmpty { parts.append(what) }
        if let note, !note.isEmpty, note != WeekdaysFormatter.label(for: weekdays) { parts.append(note) }
        parts.append(WeekdaysFormatter.accessibilityLabel(for: weekdays))
        return parts.joined(separator: ", ")
    }
}
