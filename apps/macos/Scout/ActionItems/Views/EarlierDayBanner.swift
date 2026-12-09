import SwiftUI

/// The first thing in the list when the page shows a day before today, to say why Done, Snooze and comments are off.
struct EarlierDayBanner: View {
    let day: Date
    let goToToday: () -> Void

    /// "Tuesday, December 8", the form the header's day title uses.
    static func title(for day: Date, calendar: Calendar = .current, locale: Locale = .current) -> String {
        BriefingHeaderModel.dayTitle(day, calendar: calendar, locale: locale)
    }

    static let body = "This is an earlier day, so it is read only. Change action items on today's page."

    var body: some View {
        DSBanner(tone: .info, accessibilityTitle: "Earlier day, read only") {
            DSBannerText(title: Self.title(for: day), message: Self.body,
                         actions: [ProblemAction("Go to today", perform: goToToday)])
        }
        .padding(.bottom, 16)
    }
}
