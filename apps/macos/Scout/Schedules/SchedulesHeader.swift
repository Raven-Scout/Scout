import Combine
import SwiftUI

/// Header bar for the Schedules tab. Serif title, live subtitle (count
/// active · type count · current time), view toggle (Table/Cards/Timeline),
/// and the orange + New button.
struct SchedulesHeader: View {
    /// False until the schedule has loaded: the subtitle then counts nothing.
    let isLoaded: Bool
    let slotCount: Int
    let typeCount: Int
    @Binding var viewMode: SchedulesViewMode
    let onAddSlot: () -> Void
    /// False until the schedule has loaded: adding a slot to a page that
    /// failed to load would save a file holding only that slot.
    var canAddSlot: Bool = true

    @State private var now: Date = Date()
    private let timer = Timer.publish(every: 60, on: .main, in: .common).autoconnect()

    var body: some View {
        let subtitle = Self.subtitle(isLoaded: isLoaded, slotCount: slotCount, typeCount: typeCount, time: timeString)
        HStack(alignment: .firstTextBaseline) {
            VStack(alignment: .leading, spacing: 2) {
                Text("Schedules")
                    .dsFont(.display, .serif, weight: .medium)
                    .foregroundStyle(DS.Ink.p1)
                    .glossaryHelp(.schedule)
                // A blank line keeps its height, so the header doesn't jump
                // when the schedule arrives.
                Text(subtitle ?? " ")
                    .font(DS.font(.label))
                    .foregroundStyle(DS.Ink.p3)
                    .accessibilityHidden(subtitle == nil)
            }
            Spacer()
            viewToggle
            addNewButton
        }
        .padding(.horizontal, 24)
        .padding(.vertical, 16)
        .onReceive(timer) { now = $0 }
    }

    /// The line under the title. nil while the schedule isn't loaded (before
    /// the first load, or after a failed one): a count of a list the page
    /// doesn't have would read as "Scout has no schedules". A loaded schedule
    /// with nothing in it says so in words instead of counting zero.
    nonisolated static func subtitle(isLoaded: Bool, slotCount: Int, typeCount: Int, time: String) -> String? {
        guard isLoaded else { return nil }
        guard slotCount > 0 else { return "Nothing is scheduled yet." }
        return "\(slotCount) active · \(typeCount) \(typeCount == 1 ? "type" : "types") · now \(time)"
    }

    private var timeString: String {
        let fmt = DateFormatter()
        fmt.dateFormat = "HH:mm"
        return fmt.string(from: now)
    }

    private var viewToggle: some View {
        HStack(spacing: 4) {
            Text("View")
                .font(DS.font(.label))
                .foregroundStyle(DS.Ink.p3)
                .padding(.trailing, 4)
            EditorialSegmentedControl(
                selection: $viewMode,
                options: SchedulesViewMode.allCases.map { ($0.displayName, $0) }
            )
        }
    }

    private var addNewButton: some View {
        Button(action: onAddSlot) {
            HStack(spacing: 4) {
                Image(systemName: "plus")
                Text("New")
            }
        }
        .buttonStyle(.dsPrimary)
        .disabled(!canAddSlot)
    }
}
