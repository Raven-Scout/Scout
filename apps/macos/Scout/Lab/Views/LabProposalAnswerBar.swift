import SwiftUI

/// The foot of a proposal card: Approve, Decline and "Read first", then where the answer
/// stands. While the engine works the buttons wait; if it refuses, the card says so in plain
/// words, keeps the engine's own words behind "Technical details", and can be answered again.
struct LabProposalAnswerBar: View {
    /// The proposal's title, for VoiceOver ("Approve <title>").
    let title: String
    let state: LabAnswerState?
    let onAnswer: (LabProposalAnswer) -> Void
    let onRead: () -> Void
    let onDismiss: () -> Void

    var body: some View {
        let canAnswer = LabProposalAnswers.canAnswer(state)
        VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 6) {
                Button(LabVerb.approve.title) { onAnswer(.approve) }
                    .buttonStyle(.ds(.primary, size: .small))
                    .disabled(!canAnswer)
                    .accessibilityLabel("\(LabVerb.approve.title) \(title)")
                Button(LabVerb.reject.title) { onAnswer(.decline) }
                    .buttonStyle(.ds(.secondary, size: .small))
                    .disabled(!canAnswer)
                    .accessibilityLabel("\(LabVerb.reject.title) \(title)")
                Spacer(minLength: 4)
                Button(LabListCopy.readFirst, action: onRead)
                    .buttonStyle(.ds(.link, size: .small))
                    .accessibilityLabel("\(LabListCopy.readFirst): \(title)")
            }
            if let message = LabProposalAnswers.message(state) {
                if case .refused(_, let details) = state {
                    DSBanner(tone: .warning, accessibilityTitle: message, onDismiss: onDismiss) {
                        Text(message)
                            .font(DS.font(.label))
                            .foregroundStyle(DS.Ink.p1)
                            .fixedSize(horizontal: false, vertical: true)
                        LabTechnicalDetails(lines: details)
                    }
                } else {
                    HStack(spacing: 6) {
                        ProgressView().controlSize(.small)
                        Text(message)
                            .font(DS.font(.caption))
                            .foregroundStyle(DS.Ink.p3)
                    }
                    .accessibilityElement(children: .combine)
                }
            }
        }
    }
}
