import SwiftUI

/// Sits above the dateline when the page shows a day before today, to say why Done, Snooze and comments are off.
struct EarlierDayBanner: View {
    let day: Date
    let goToToday: () -> Void

    /// "Tuesday, December 8", the form the dateline uses.
    static func dayLabel(_ day: Date) -> String {
        let fmt = DateFormatter()
        fmt.dateFormat = "EEEE, MMMM d"
        fmt.timeZone = .current
        return fmt.string(from: day)
    }

    static func message(for day: Date) -> String {
        "You are looking at \(dayLabel(day)), as the file stood at the end of that day. "
            + "Action items can be changed only on today."
    }

    var body: some View {
        DSBanner(tone: .info, accessibilityTitle: "Earlier day, read only") {
            DSBannerText(title: Self.message(for: day),
                         actions: [ProblemAction("Go to today", perform: goToToday)])
        }
        .padding(.bottom, 16)
    }
}
