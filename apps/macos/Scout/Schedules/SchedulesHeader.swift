import SwiftUI

/// Header bar for the Schedules page: the title, one sentence on what runs
/// next and when, and the button that adds a schedule.
struct SchedulesHeader: View {
    /// The sentence under the title (`subtitle(…)`); nil shows a blank line.
    let subtitle: String?
    let onAddSlot: () -> Void
    /// False until the schedule has loaded: adding a schedule to a page that
    /// failed to load would save a file holding only that schedule.
    var canAddSlot: Bool = true

    var body: some View {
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
                    .foregroundStyle(DS.Ink.p2)
                    .fixedSize(horizontal: false, vertical: true)
                    .accessibilityHidden(subtitle == nil)
                    .accessibilityIdentifier("schedules-next")
            }
            Spacer()
            Button(action: onAddSlot) {
                HStack(spacing: 4) {
                    Image(systemName: "plus")
                    Text("New schedule")
                }
            }
            .buttonStyle(.dsPrimary)
            .disabled(!canAddSlot)
        }
        .padding(.horizontal, 24)
        .padding(.vertical, 16)
    }

    /// The sentence under the title. nil while the page doesn't know enough
    /// to say one: the schedule isn't loaded (before the first load, or after
    /// a failed one), so a line here would read as "Scout has no schedules";
    /// or the run history isn't read yet, so the page can't tell whether a
    /// usage limit is holding the runs. A loaded schedule with nothing in it
    /// says so. Held runs say when they start again (`held`) rather than
    /// promise a time; otherwise it is the next run (`next`).
    nonisolated static func subtitle(isLoaded: Bool, slotCount: Int, historyLoaded: Bool, held: String?,
                                     next: String?) -> String? {
        guard isLoaded else { return nil }
        guard slotCount > 0 else { return "Nothing is scheduled yet." }
        guard historyLoaded else { return nil }
        if let held { return held }
        return next ?? "Nothing is scheduled to run."
    }
}
