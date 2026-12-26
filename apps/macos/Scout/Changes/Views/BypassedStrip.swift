import SwiftUI

/// "Changed a rule without asking", told and never asked: run commits the engine flagged as changing a rule about
/// what Scout may do, or one of those settings, directly instead of waiting for the owner's OK.
///
/// The `.thisWeek` part is one line in "This week" ("Scout changed one of its own rules without asking this week."),
/// with the rows behind "See them"; it draws nothing in a week with none. The `.before` part is one grey line at the
/// foot of the history with the older ones' count, opened ten rows at a time. A row whose change is in the list
/// opens its detail, where Undo is. When the engine couldn't say (`items` nil) the `.thisWeek` part says so: unknown
/// is never shown as "none". Drawn in the page's plain ink: it reports, it asks nothing.
struct BypassedStrip: View {
    enum Part: Equatable { case thisWeek, before }

    let items: [GovernanceBypass]?
    let part: Part
    /// The last day of "this week", passed in so the split is deterministic under test.
    let anchor: Date
    var calendar: Calendar = .current
    /// Whether a change id has a detail to open: "Open" is offered only then.
    var canOpen: (String) -> Bool = { _ in true }
    let onOpen: (String) -> Void

    /// This week's rows, behind "See them".
    @State private var showsRecent = false
    /// The older rows behind the grey line.
    @State private var showsOlder = false
    /// How many of the older rows are on screen while the grey line is open.
    @State private var olderLimit = FlaggedEdits.olderPage

    static let unknownNote = "Couldn't check whether Scout changed a rule without asking."
    static let seeLabel = "See them"

    /// Newest first, leaving out the ones the engine says were already undone.
    static func open(_ items: [GovernanceBypass]) -> [GovernanceBypass] { FlaggedEdits.open(items) }

    /// "Changed privacy rules and who approves what": built from the reasons, never from the run's own summary of
    /// its commit, which can name files or say anything.
    static func touchedLine(_ item: GovernanceBypass) -> String {
        let words = item.reasonWords
        switch words.count {
        case 0: return "Changed its own rules"
        case 1: return "Changed \(words[0])"
        default: return "Changed \(words.dropLast().joined(separator: ", ")) and \(words[words.count - 1])"
        }
    }

    static func showMoreLabel(_ count: Int) -> String { "Show \(count) more" }

    var body: some View {
        if let items {
            let flagged = FlaggedEdits(items, anchor: anchor, calendar: calendar)
            switch part {
            case .thisWeek: recent(flagged)
            case .before: older(flagged)
            }
        } else if part == .thisWeek {
            Text(Self.unknownNote)
                .font(DS.font(.caption))
                .foregroundStyle(DS.Ink.p3)
                .frame(maxWidth: .infinity, alignment: .leading)
        }
    }

    @ViewBuilder
    private func recent(_ flagged: FlaggedEdits) -> some View {
        if let line = flagged.recentLine {
            VStack(alignment: .leading, spacing: 8) {
                HStack(alignment: .firstTextBaseline, spacing: 10) {
                    Text(line)
                        .font(DS.font(.label))
                        .foregroundStyle(DS.Ink.p1)
                        .fixedSize(horizontal: false, vertical: true)
                    Button(showsRecent ? "Hide" : Self.seeLabel) { showsRecent.toggle() }
                        .buttonStyle(.ds(.secondary, size: .small))
                        .accessibilityLabel(showsRecent ? "Hide them" : "See the rules it changed")
                    Spacer(minLength: 0)
                }
                if showsRecent {
                    ForEach(flagged.recent) { item in row(item) }
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .accessibilityElement(children: .contain)
            .accessibilityLabel(FlaggedEdits.title)
        }
    }

    @ViewBuilder
    private func older(_ flagged: FlaggedEdits) -> some View {
        if let line = flagged.olderLine(now: anchor, calendar: calendar) {
            VStack(alignment: .leading, spacing: 10) {
                HStack(alignment: .firstTextBaseline, spacing: 10) {
                    Text(line)
                        .font(DS.font(.caption))
                        .foregroundStyle(DS.Ink.p3)
                        .fixedSize(horizontal: false, vertical: true)
                    Button(showsOlder ? "Hide" : "Show") {
                        showsOlder.toggle()
                        olderLimit = FlaggedEdits.olderPage
                    }
                        .buttonStyle(.ds(.secondary, size: .small))
                        .accessibilityLabel(showsOlder ? "Hide the older ones" : "Show the older ones")
                    Spacer(minLength: 0)
                }
                if showsOlder {
                    ForEach(flagged.olderRows(limit: olderLimit)) { item in row(item) }
                    let more = flagged.nextOlderCount(limit: olderLimit)
                    if more > 0 {
                        Button(Self.showMoreLabel(more)) { olderLimit += FlaggedEdits.olderPage }
                            .buttonStyle(.ds(.secondary, size: .small))
                    }
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
        }
    }

    private func row(_ item: GovernanceBypass) -> some View {
        HStack(alignment: .top, spacing: 12) {
            VStack(alignment: .leading, spacing: 3) {
                Text(verbatim: Self.touchedLine(item))
                    .font(DS.font(.label, weight: .semibold))
                    .foregroundStyle(DS.Ink.p1)
                    .fixedSize(horizontal: false, vertical: true)
                Text(verbatim: FlaggedEdits.day(item.ts, now: anchor, calendar: calendar))
                    .font(DS.font(.caption))
                    .foregroundStyle(DS.Ink.p3)
            }
            Spacer(minLength: 8)
            if let change = item.change, canOpen(change) {
                Button("Open") { onOpen(change) }
                    .buttonStyle(.ds(.secondary, size: .small))
                    .accessibilityLabel("Open: \(Self.touchedLine(item))")
            }
        }
        .padding(.leading, 12)
    }
}
