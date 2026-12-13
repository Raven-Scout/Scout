import SwiftUI

/// "This week", near the top of the Changes page: what Scout changed about how it works for the owner in the seven
/// days the engine's digest covers, every other kind of change counted on one line with the rows one click away,
/// rules it changed without asking (told, never asked), and the changes still on trial, ending soonest first.
struct ThisWeekCard: View {
    let week: ChangeWeek
    /// The few trials the digest lists, ending soonest first.
    let testing: [DigestTesting]
    /// How many changes are on trial in all (`testingCount(rows:listed:)`).
    let testingCount: Int
    /// `governance_bypassed`, nil when the engine couldn't say; not drawn at all while the history is unconfirmed.
    let flagged: [GovernanceBypass]?
    let showsFlagged: Bool
    let anchor: Date
    var calendar: Calendar = .current
    /// Whether a change has a detail to open.
    let canOpen: (ChangeRow) -> Bool
    let onOpen: (String) -> Void

    @State private var showsOthers = false

    static let quietMessage = "Nothing to report yet this week."

    var body: some View {
        let works = week.rows.filter { ChangeGroup.of($0) == .works }
        let others = week.groups.filter { $0.group != .works }
        let trials = Self.trialsToList(testing, week: week)
        VStack(alignment: .leading, spacing: 12) {
            Text(Self.title(week, anchor: anchor, calendar: calendar))
                .dsFont(.body, .serif, weight: .semibold)
                .foregroundStyle(DS.Ink.p1)
            if Self.isQuiet(week: week, testingCount: testingCount, flagged: showsFlagged ? flagged : [],
                            calendar: calendar) {
                Text(Self.quietMessage)
                    .font(DS.font(.label))
                    .foregroundStyle(DS.Ink.p2)
            }
            if !works.isEmpty {
                section(Self.worksTitle(works.count)) {
                    ForEach(works) { line($0) }
                }
            }
            if !others.isEmpty {
                VStack(alignment: .leading, spacing: 6) {
                    HStack(alignment: .firstTextBaseline, spacing: 10) {
                        Text(Self.alsoLine(others.map { ($0.group, $0.rows.count) }, afterWorks: !works.isEmpty))
                            .font(DS.font(.label))
                            .foregroundStyle(DS.Ink.p2)
                            .fixedSize(horizontal: false, vertical: true)
                        Button(showsOthers ? "Hide" : "Show") { showsOthers.toggle() }
                            .buttonStyle(.ds(.secondary, size: .small))
                            .accessibilityLabel(showsOthers ? "Hide the other changes" : "Show the other changes")
                        Spacer(minLength: 0)
                    }
                    if showsOthers {
                        ForEach(others) { part in
                            section(part.group.heading(part.rows.count)) {
                                ForEach(part.rows) { line($0) }
                            }
                        }
                    }
                }
            }
            if showsFlagged {
                BypassedStrip(items: flagged, part: .thisWeek, anchor: anchor, calendar: calendar,
                              canOpen: { id in week.rows.first { $0.id == id }.map(canOpen) ?? true },
                              onOpen: onOpen)
            }
            if testingCount > 0 {
                section(Self.trialTitle(testingCount, listed: trials.count)) {
                    ForEach(trials) { item in
                        HStack(alignment: .firstTextBaseline, spacing: 6) {
                            Text("•").foregroundStyle(DS.Ink.p3).accessibilityHidden(true)
                            Text(verbatim: item.summary)
                                .font(DS.font(.label))
                                .foregroundStyle(DS.Ink.p1)
                                .fixedSize(horizontal: false, vertical: true)
                            Text(Self.daysLeft(item.daysLeft))
                                .font(DS.font(.caption))
                                .foregroundStyle(DS.Ink.p3)
                        }
                    }
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .editorialCard()
        .accessibilityElement(children: .contain)
        .accessibilityLabel("This week")
    }

    private func section<Content: View>(_ title: String, @ViewBuilder content: () -> Content) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(title)
                .font(DS.font(.label, weight: .semibold))
                .foregroundStyle(DS.Ink.p1)
            content()
        }
    }

    private func line(_ row: ChangeRow) -> some View {
        ChangeCard(row: row, onOpen: canOpen(row) ? { onOpen(row.id) } : nil, now: anchor, calendar: calendar)
    }

    // MARK: - Words (pure, so they are unit-tested)

    /// "This week · Nov 10 to 16".
    nonisolated static func title(_ week: ChangeWeek, anchor: Date, calendar: Calendar) -> String {
        "This week · " + ChangeWeeks.span(first: week.first, last: week.last, anchor: anchor, calendar: calendar)
    }

    nonisolated static func worksTitle(_ count: Int) -> String {
        "Scout changed how it works for you (\(count))"
    }

    /// "Also: 1 fix to its own scripts and checks · 2 updates of Scout"; without "Also" when nothing above it.
    nonisolated static func alsoLine(_ parts: [(ChangeGroup, Int)], afterWorks: Bool) -> String {
        let text = parts.map { $0.0.counted($0.1) }.joined(separator: " · ")
        return afterWorks ? "Also: \(text)" : text.prefix(1).uppercased() + text.dropFirst()
    }

    /// The changes on trial: the same rule the engine uses to pick the ones it lists.
    nonisolated static func onTrial(_ rows: [ChangeRow]) -> [ChangeRow] {
        rows.filter { $0.test.state == "testing" }
    }

    /// How many changes are on trial: the rows on trial in the change list, and never fewer than the
    /// digest itself lists.
    nonisolated static func testingCount(rows: [ChangeRow], listed: Int) -> Int {
        max(onTrial(rows).count, listed)
    }

    /// The trials the digest lists that aren't already lines above (this week's own changes show their trial on
    /// their line): nothing is said twice.
    nonisolated static func trialsToList(_ testing: [DigestTesting], week: ChangeWeek) -> [DigestTesting] {
        let shown = Set(week.rows.map(\.id))
        return testing.filter { !shown.contains($0.id) }
    }

    /// "Still on trial (11). Ending soonest:" over a list; "Still on trial (2)" when every one is a line above.
    nonisolated static func trialTitle(_ count: Int, listed: Int) -> String {
        listed == 0 ? "Still on trial (\(count))" : "Still on trial (\(count)). Ending soonest:"
    }

    nonisolated static func daysLeft(_ days: Int) -> String {
        switch days {
        case ...0: return "ends today"
        case 1: return "ends tomorrow"
        default: return "\(days) days left"
        }
    }

    /// Nothing changed, nothing on trial and no rule changed without asking this week. A week whose flagged edits
    /// couldn't be read (`flagged` nil) is not called quiet.
    nonisolated static func isQuiet(week: ChangeWeek, testingCount: Int, flagged: [GovernanceBypass]?,
                                    calendar: Calendar = .current) -> Bool {
        guard let flagged else { return false }
        return week.rows.isEmpty && testingCount == 0
            && FlaggedEdits(flagged, anchor: week.last, calendar: calendar).recent.isEmpty
    }
}
