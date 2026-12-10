import SwiftUI

/// "Changed a rule without asking": run commits the engine flagged as changing a rule about what Scout may do, or
/// one of those settings, directly instead of waiting in "Needs your OK". Only the ones from the last two weeks
/// are shown as rows, each with what it touched in plain words; one that is a change in the list opens its detail,
/// where Undo is. Anything older is one grey line with its count, opened with one click and ten rows at a time.
/// With nothing flagged the strip draws nothing. When the engine couldn't say (`items` nil) it says so: unknown is
/// never shown as "none". The strip reports; it asks nothing, so it is drawn in the page's plain ink.
struct BypassedStrip: View {
    let items: [GovernanceBypass]?
    /// Passed in so the split by age is deterministic under test.
    let now: Date
    /// Whether a change id has a detail to open: "Open" is offered only then.
    var canOpen: (String) -> Bool = { _ in true }
    let onOpen: (String) -> Void

    /// The recent rows past the first five, shown after "Show N more".
    @State private var showsAllRecent = false
    /// The older rows behind the grey line.
    @State private var showsOlder = false
    /// How many of the older rows are on screen while the grey line is open.
    @State private var olderLimit = FlaggedEdits.olderPage

    static let unknownNote = "Couldn't check whether Scout changed a rule without asking."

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
            listed(FlaggedEdits(items, now: now))
        } else {
            Text(Self.unknownNote)
                .font(DS.font(.caption))
                .foregroundStyle(DS.Ink.p3)
                .frame(maxWidth: .infinity, alignment: .leading)
        }
    }

    @ViewBuilder
    private func listed(_ flagged: FlaggedEdits) -> some View {
        if flagged.showsCard {
            VStack(alignment: .leading, spacing: 10) {
                Text(FlaggedEdits.title)
                    .dsFont(.body, .serif, weight: .semibold)
                    .foregroundStyle(DS.Ink.p1)
                ForEach(showsAllRecent ? flagged.recent : flagged.rows) { item in row(item) }
                if flagged.foldedRecentCount > 0 {
                    Button(showsAllRecent ? "Show fewer" : Self.showMoreLabel(flagged.foldedRecentCount)) {
                        showsAllRecent.toggle()
                    }
                    .buttonStyle(.ds(.secondary, size: .small))
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .editorialCard()
            .accessibilityElement(children: .contain)
            .accessibilityLabel(FlaggedEdits.title)
        }
        if let line = flagged.olderLine(now: now) {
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
                Text(verbatim: FlaggedEdits.day(item.ts, now: now))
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
    }
}
