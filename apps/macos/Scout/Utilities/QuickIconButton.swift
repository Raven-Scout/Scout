import SwiftUI

/// A row's quick action: one symbol in a small raised box (the prototype's `.meta .qa button`). The action
/// items' rows and the Questions page's rows both draw theirs with it, so the two lists cannot drift.
struct QuickIconButton: View {
    static let box = CGSize(width: 28, height: 26)
    /// Between two of them in a row.
    static let spacing: CGFloat = 4
    static let radius: CGFloat = DS.buttonCornerRadius

    let systemImage: String
    /// What VoiceOver reads; a row names its subject here ("Mark done: Reply to Priya").
    let label: String
    /// The tooltip's words before the key.
    let help: String
    var shortcut: KeyboardShortcut? = nil
    let action: () -> Void

    var body: some View {
        Button(action: action) {
            Image(systemName: systemImage)
                .font(DS.font(.caption))
                .foregroundStyle(DS.Ink.p2)
                .frame(width: Self.box.width, height: Self.box.height)
                .background(RoundedRectangle(cornerRadius: Self.radius)
                    .fill(DS.Paper.raised).stroke(DS.Rule.hard, lineWidth: 0.5))
        }
        .buttonStyle(.plainHit) // ds-guard: hit area, an icon button
        .keyboardShortcut(shortcut)
        .help(ShortcutLabel.help(help, shortcut))
        .accessibilityLabel(label)
    }
}
