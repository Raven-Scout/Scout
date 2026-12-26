import SwiftUI

/// The Schedules page's one list: what is still to come, a heading per day,
/// each schedule one row that opens its editor. A new schedule that isn't
/// saved yet leads the list. One Tab stop; ↑ ↓ Home End move between rows
/// once the list has the keys, and a click on a row gives it them.
struct SchedulesList: View {
    let agenda: SchedulesAgenda
    let newDraftSlot: Slot?
    @Binding var selectedSlotKey: String?
    /// Run-health lines by schedule (`RunOutcomeDisplay.slotWarnings`): warnings, and a Skip
    /// schedule's run skipped because the Mac was asleep, as information.
    var warnings: [String: [RunOutcomeDisplay.SlotWarning]] = [:]
    /// Schedules holding edits that aren't saved yet.
    var unsavedKeys: Set<String> = []
    /// The clock the agenda was composed at.
    var now: Date = Date()
    /// Whether a usage limit is holding the runs, as the agenda was composed.
    var hold: SchedulesAgenda.Hold = .none
    var onOpenHealth: () -> Void = {}

    /// A row is a plain button, which doesn't take focus on a click, so the
    /// click sets it: the arrows work at once.
    @FocusState private var listFocused: Bool

    /// The rows in the order drawn: the new schedule first, then the agenda.
    static func keyboardOrder(agenda: SchedulesAgenda, newDraftSlot: Slot?) -> [String] {
        (newDraftSlot.map { [$0.key] } ?? []) + agenda.keys
    }

    /// The schedule VoiceOver names as the arrow keys reach `key`.
    static func name(of key: String, agenda: SchedulesAgenda, newDraftSlot: Slot?) -> String? {
        if let newDraftSlot, newDraftSlot.key == key { return SchedulesListRow.newScheduleName }
        return agenda.sections.lazy.flatMap(\.rows).first { $0.slot.key == key }?.slot.displayName
    }

    var body: some View {
        ScrollViewReader { proxy in
            // Reading the scale here re-lays the rows out when Text size changes.
            let scale = TextScale.shared.factor
            GeometryReader { geo in
                rows(SchedulesRowLayout(scale: scale, available: geo.size.width))
            }
            .dsFocusContainer($listFocused)
            .keyboardListNavigation(
                when: listFocused,
                ids: { Self.keyboardOrder(agenda: agenda, newDraftSlot: newDraftSlot) },
                selection: $selectedSlotKey,
                announce: { Self.name(of: $0, agenda: agenda, newDraftSlot: newDraftSlot) }
            ) { key in
                proxy.scrollTo(key)
            }
        }
    }

    private func rows(_ layout: SchedulesRowLayout) -> some View {
        // The row the ring marks while the list has the keys: the open one,
        // else the first, which ↓ picks from nothing.
        let ringed = KeyboardListNavigation.ringed(
            selectedSlotKey, in: Self.keyboardOrder(agenda: agenda, newDraftSlot: newDraftSlot))
        return ScrollView {
            // Not lazy: the list is a handful of rows, and a lazy stack doesn't
            // tell VoiceOver about a link that appears under a row already drawn.
            VStack(alignment: .leading, spacing: 0) {
                if let draft = newDraftSlot {
                    heading("New")
                    item(SchedulesAgenda.Row(slot: draft, nextStart: nil), isNew: true, note: "Not saved yet",
                         isNext: false, ringed: ringed, layout: layout)
                }
                ForEach(agenda.sections) { section in
                    heading(SchedulesAgenda.title(section.group, now: now, hold: hold))
                    ForEach(section.rows) { row in
                        let isNext = row.slot.key == agenda.next?.slot.key
                        item(row, isNew: false,
                             note: unsavedKeys.contains(row.slot.key)
                                ? "Edits not saved"
                                : SchedulesAgenda.note(for: row, in: section.group, isNext: isNext, now: now),
                             isNext: isNext, ringed: ringed, layout: layout)
                    }
                }
            }
            .padding(.bottom, 12)
        }
    }

    /// One line: a heading never wraps.
    private func heading(_ text: String) -> some View {
        Text(text)
            .font(DS.font(.caption2, weight: .medium))
            .tracking(1)
            .textCase(.uppercase)
            .foregroundStyle(DS.Ink.p4)
            .lineLimit(1)
            .padding(.horizontal, SchedulesRowLayout.hPadding)
            .padding(.top, 16)
            .padding(.bottom, 6)
            .accessibilityAddTraits(.isHeader)
    }

    @ViewBuilder
    private func item(_ row: SchedulesAgenda.Row, isNew: Bool, note: String?, isNext: Bool, ringed: String?,
                      layout: SchedulesRowLayout) -> some View {
        let key = row.slot.key
        let isSelected = selectedSlotKey == key
        VStack(alignment: .leading, spacing: 0) {
            // A button, not a tap gesture, so VoiceOver reads each row as a
            // button. No Tab stop of its own: the list's is, and the arrow
            // keys reach the rows.
            Button {
                selectedSlotKey = key
                // In the click's own action: set a turn later, a focus move
                // out of the sidebar is dropped.
                listFocused = true
            } label: {
                SchedulesListRow(row: row, isNew: isNew, isNext: isNext, isSelected: isSelected, note: note,
                                 layout: layout)
                    .contentShape(Rectangle())
            }
            .buttonStyle(.plainHit)
            .dsContainerItem()
            // Drawn inside the row, which runs edge to edge: around it, the
            // scroll view clipped the ring.
            .dsCursorRing(ringed == key, cornerRadius: 6, outset: -2)
            .accessibilitySelected(isSelected)
            .accessibilityHint("Opens this schedule's settings")
            .accessibilityIdentifier("schedules-row-\(key)")
            // The arrow keys stop on rows, not on the link under one, so the
            // row carries the link's action too: VoiceOver's Actions rotor
            // reaches Health from the row the keys are on.
            .modifier(SlotWarningAction(warnings: warnings[key] ?? [], onOpenHealth: onOpenHealth))
            // Beside the row, not inside it: a link of its own to the Health page.
            SlotWarningLink(warnings: warnings[key] ?? [], onOpenHealth: onOpenHealth)
                .padding(.leading, layout.textLeading)
                .padding(.trailing, SchedulesRowLayout.hPadding)
                .padding(.bottom, 6)
            Divider().background(DS.Rule.soft)
        }
        .id(key)
    }
}

/// Where a row's columns go at a given width and Text size. The time and the
/// end note hold short text, so they widen with Settings ▸ General ▸ Text
/// size. The few words on what the run does show only when there is room for
/// them beside the name; the row never scrolls sideways.
nonisolated struct SchedulesRowLayout: Equatable, Sendable {
    /// The Text size multiplier (`TextScale.factor`); 1 is Standard.
    let scale: CGFloat
    let showsDescription: Bool

    static let spacing: CGFloat = 14
    static let hPadding: CGFloat = 16
    /// The mark on the next run.
    static let marker: CGFloat = 10

    init(scale: CGFloat = 1, available: CGFloat) {
        self.scale = max(1, scale)
        showsDescription = available >= Self.minWidthWithDescription(scale: max(1, scale))
    }

    /// Holds "12:30 PM" in the row's mono headline.
    var time: CGFloat { (86 * scale).rounded(.up) }
    /// The name's column when the description sits beside it.
    var name: CGFloat { (230 * scale).rounded(.up) }
    var description: CGFloat { (180 * scale).rounded(.up) }
    /// Holds "Edits not saved" and "in 2 h 10 min".
    var note: CGFloat { (130 * scale).rounded(.up) }

    /// Where a row's name starts, so a line under the row lines up with it.
    var textLeading: CGFloat { Self.hPadding + Self.marker + Self.spacing + time + Self.spacing }

    static func minWidthWithDescription(scale: CGFloat) -> CGFloat {
        let columns = (86 + 230 + 180 + 130) * scale
        return columns.rounded(.up) + marker + spacing * 4 + hPadding * 2
    }
}
