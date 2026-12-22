import SwiftUI

/// "You and Scout this week": the two plain sentences of `EngagementWords`, and the weekly trend behind
/// "Show trend". Drawn only from a read snapshot, so it never says a number it hasn't read.
struct EngagementCard: View {
    let snapshot: ChangesSnapshot
    let today: Date
    var calendar: Calendar = .current
    /// Opens a change from a dot on the trend.
    let onSelect: (String) -> Void

    @State private var showsTrend = false

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text(EngagementWords.heading)
                .dsFont(.body, .serif, weight: .semibold)
                .foregroundStyle(DS.Ink.p1)
            ForEach(EngagementWords.sentences(snapshot), id: \.self) { sentence in
                Text(verbatim: sentence)
                    .font(DS.font(.label))
                    .foregroundStyle(DS.Ink.p1)
                    .fixedSize(horizontal: false, vertical: true)
            }
            Button(showsTrend ? "Hide trend" : "Show trend") { showsTrend.toggle() }
                .buttonStyle(.ds(.secondary, size: .small))
            if showsTrend {
                EngagementTrendView(days: snapshot.engagement.days, changes: snapshot.changes.changes,
                                    today: today, calendar: calendar, onSelect: onSelect)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .editorialCard()
        .accessibilityElement(children: .contain)
        .accessibilityLabel(EngagementWords.heading)
    }
}

/// "Did it help?": one paragraph from the trial counts already in the snapshot (`DidItHelp`).
struct DidItHelpCard: View {
    let paragraph: String

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(DidItHelp.heading)
                .dsFont(.body, .serif, weight: .semibold)
                .foregroundStyle(DS.Ink.p1)
            Text(verbatim: paragraph)
                .font(DS.font(.label))
                .foregroundStyle(DS.Ink.p1)
                .fixedSize(horizontal: false, vertical: true)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .editorialCard()
        .accessibilityElement(children: .contain)
        .accessibilityLabel(DidItHelp.heading)
    }
}
