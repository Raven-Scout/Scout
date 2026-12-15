import SwiftUI

/// The Daily Briefing's day controls in its header: the day before, a calendar to pick any day, the day
/// after, and Today when another day is shown.
struct DayNavigator: View {
    @Binding var date: Date
    let today: Date

    @State private var calendarPopoverOpen = false

    var body: some View {
        HStack(spacing: 4) {
            Button {
                if let d = Calendar(identifier: .iso8601).date(byAdding: .day, value: -1, to: date) {
                    date = d
                }
            } label: { Image(systemName: "chevron.left") }
            .help("Previous day")
            .accessibilityLabel("Previous day")

            Button { calendarPopoverOpen.toggle() } label: {
                Text(formattedDate).monospacedDigit()
            }
            .help("Pick a day")
            .accessibilityLabel("Pick a day")
            .accessibilityValue(formattedDate)
            .popover(isPresented: $calendarPopoverOpen, arrowEdge: .bottom) {
                DatePicker("", selection: $date, displayedComponents: .date)
                    .datePickerStyle(.graphical)
                    .labelsHidden()
                    .padding(12)
            }

            Button {
                if let d = Calendar(identifier: .iso8601).date(byAdding: .day, value: 1, to: date) {
                    date = d
                }
            } label: { Image(systemName: "chevron.right") }
            .help("Next day")
            .accessibilityLabel("Next day")

            if !Calendar.current.isDate(date, inSameDayAs: today) {
                Button("Today") { date = today }
                    .padding(.leading, 4)
            }
        }
        .buttonStyle(.ds(.secondary, size: .small))
        .fixedSize()
    }

    private var formattedDate: String {
        let fmt = DateFormatter()
        fmt.dateFormat = "d. M. yyyy"
        return fmt.string(from: date)
    }
}
