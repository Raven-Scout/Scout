import SwiftUI

/// One change as a line: what it did, why when the engine recorded a reason, the day, where its trial stands while
/// it is on one, and a mark only when there is something to say (helped, looks harmful, undone, changed a rule
/// without asking). Pressing it opens the change's detail; a change whose detail would say no more than the line
/// (`onOpen` nil) is plain text, not a button.
struct ChangeCard: View {
    let row: ChangeRow
    let onOpen: (() -> Void)?
    /// For the trial line's day.
    var now: Date = Date()
    var calendar: Calendar = .current

    /// Newest first; ties keep the engine's order.
    static func newestFirst(_ rows: [ChangeRow]) -> [ChangeRow] { ChangeWeeks.newestFirst(rows) }

    var body: some View {
        if let onOpen {
            Button(action: onOpen) { content.contentShape(Rectangle()) }
                .buttonStyle(.plain)
                .accessibilityElement(children: .combine)
                .accessibilityLabel(Self.spokenLabel(row))
                .accessibilityHint("Opens the details")
        } else {
            content
                .accessibilityElement(children: .combine)
                .accessibilityLabel(Self.spokenLabel(row))
        }
    }

    private var content: some View {
        HStack(alignment: .top, spacing: 12) {
            VStack(alignment: .leading, spacing: 3) {
                Text(verbatim: row.summary)
                    .font(DS.font(.label))
                    .foregroundStyle(DS.Ink.p1)
                    .fixedSize(horizontal: false, vertical: true)
                if let reason = DetailModel.gloss(row.why) {
                    Text(verbatim: reason)
                        .font(DS.font(.caption))
                        .foregroundStyle(DS.Ink.p3)
                        .fixedSize(horizontal: false, vertical: true)
                }
                Text(verbatim: Self.dayLine(row, now: now, calendar: calendar))
                    .font(DS.font(.caption2))
                    .foregroundStyle(DS.Ink.p4)
            }
            Spacer(minLength: 8)
            VStack(alignment: .trailing, spacing: 6) {
                VerdictPill(test: row.test)
                if !row.governanceBypass.isEmpty {
                    DSPill(Self.bypassPill, tone: .warn, symbol: "exclamationmark.shield")
                }
            }
        }
        .padding(.vertical, 4)
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    /// The pill on a change the engine flagged as changing a rule without asking.
    static let bypassPill = "Without asking"

    /// "Nov 14", then "On trial until Nov 28." while the change is on trial.
    static func dayLine(_ row: ChangeRow, now: Date, calendar: Calendar = .current) -> String {
        let day = FlaggedEdits.day(row.ts, now: now, calendar: calendar)
        guard row.test.state == "testing", row.test.rolledBackBy == nil,
              let trial = ChangeDescription.trialLine(row, now: now, calendar: calendar) else { return day }
        return "\(day) · \(trial)"
    }

    /// What a screen reader says: the summary, then the reason, the verdict and the flag, each only when there
    /// is one. Never an id.
    static func spokenLabel(_ row: ChangeRow) -> String {
        var parts = [row.summary]
        if let reason = DetailModel.gloss(row.why) { parts.append(reason) }
        if let verdict = VerdictPill.spokenLabel(row.test) { parts.append(verdict) }
        if !row.governanceBypass.isEmpty { parts.append(FlaggedEdits.title) }
        return parts.joined(separator: ". ")
    }
}
