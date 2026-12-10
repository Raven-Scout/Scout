import SwiftUI

/// The one mark the Schedules list puts on a schedule whose last run needs a
/// look, or that a Skip schedule skipped because the Mac was asleep (shown as
/// information): a short line under its row that opens the Health page, which
/// has the explanation and the fix. Read from the run ledger's findings about
/// a schedule (`RunOutcomeDisplay.slotWarnings`). Draws nothing when Health
/// has nothing to say about the schedule.
struct SlotWarningLink: View {
    /// Most serious first.
    let warnings: [RunOutcomeDisplay.SlotWarning]
    let onOpenHealth: () -> Void

    var body: some View {
        if let first = warnings.first {
            Button(action: onOpenHealth) {
                HStack(alignment: .firstTextBaseline, spacing: 5) {
                    Image(systemName: ProblemView.symbol(first.severity))
                        .foregroundStyle(ProblemView.tint(first.severity))
                    Text(Self.text(warnings))
                        .multilineTextAlignment(.leading)
                    Image(systemName: "chevron.right")
                }
            }
            .buttonStyle(.ds(.link, size: .small))
            .help("See what happened on the Health page")
            .accessibilityLabel("\(ProblemView.severityWord(first.severity)): \(Self.text(warnings))")
            .accessibilityHint("Opens the Health page")
        }
    }

    /// One line whatever the count: the most serious finding, and how many
    /// more the Health page lists.
    nonisolated static func text(_ warnings: [RunOutcomeDisplay.SlotWarning]) -> String {
        guard let first = warnings.first else { return "" }
        return warnings.count > 1 ? "\(first.text), and \(warnings.count - 1) more" : first.text
    }
}

/// The needs-a-look link's action, on the schedule's row: the arrow keys
/// stop on rows, so a VoiceOver user on a row reaches Health without
/// leaving the list. No action when the schedule has no line; the row
/// keeps its identity either way, so a line arriving doesn't rebuild it.
struct SlotWarningAction: ViewModifier {
    let warnings: [RunOutcomeDisplay.SlotWarning]
    let onOpenHealth: () -> Void

    func body(content: Content) -> some View {
        content.accessibilityActions {
            if !warnings.isEmpty {
                Button("See what happened", action: onOpenHealth)
            }
        }
    }
}
