import SwiftUI

/// Sits above the dateline when the page shows a day before today, to say why Done, Snooze and comments are off.
struct EarlierDayBanner: View {
    let day: Date
    let goToToday: () -> Void

    /// "Tuesday, December 8", the form the dateline uses.
    static func message(for day: Date, locale: Locale = .current) -> String {
        "You are looking at \(ActionItemsDay.longLabel(day, locale: locale)), as the file stood at the end of that day. "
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
