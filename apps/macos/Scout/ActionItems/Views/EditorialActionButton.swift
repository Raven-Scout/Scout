import SwiftUI

/// Flat editorial action button: the handoff bundle's `.act` / `.act.primary`
/// language, with an optional keycap hint. Shared by the task action row and
/// the comment composer and editor so the card reads as one surface.
///
/// The keycap is drawn from `keyboardShortcut`, the shortcut the button
/// binds, so it shows only while the key works. It used to be a separate
/// string, and Done showed "⌘↵" with nothing bound (UI audit #42).
struct EditorialActionButton: View {
    enum Style { case primary, plain }

    let label: String
    let systemImage: String?
    let style: Style
    /// Bound on the inner `Button` itself, so it works however the caller
    /// wraps this view, and drawn as the keycap. nil: no key, no keycap.
    let keyboardShortcut: KeyboardShortcut?
    /// A key the caller's own key handler binds (the action item page's bare letters, which a button must
    /// not bind or a text field would lose them): drawn as the keycap and named in the tooltip, not bound
    /// here. Ignored when `keyboardShortcut` is set.
    let keycap: KeyboardShortcut?
    /// The tooltip's words before the key, when they are not the label's ("Mark done (D)").
    let helpTitle: String?
    let action: () -> Void

    @Environment(\.isEnabled) private var isEnabled

    init(
        _ label: String,
        systemImage: String? = nil,
        style: Style = .plain,
        keyboardShortcut: KeyboardShortcut? = nil,
        keycap: KeyboardShortcut? = nil,
        help: String? = nil,
        action: @escaping () -> Void
    ) {
        self.label = label
        self.systemImage = systemImage
        self.style = style
        self.keyboardShortcut = keyboardShortcut
        self.keycap = keycap
        self.helpTitle = help
        self.action = action
    }

    var body: some View {
        Button(action: action) {
            HStack(spacing: 5) {
                if let systemImage {
                    Image(systemName: systemImage)
                        .font(DS.font(.caption2))
                }
                Text(label)
                    .font(DS.font(.caption, weight: .medium))
                if let shown = keyboardShortcut ?? keycap {
                    Text(ShortcutLabel.text(shown))
                        .font(DS.font(.caption2, .mono, weight: .medium))
                        // The prototype's `.kbd`: ink3, readable beside the label.
                        .foregroundStyle(DS.Ink.p3)
                        .padding(.horizontal, 3)
                        .padding(.vertical, 1)
                        .overlay(RoundedRectangle(cornerRadius: 3).strokeBorder(DS.Rule.soft, lineWidth: 0.5))
                        .padding(.leading, 2)
                        // The tooltip names the key; VoiceOver reads the button's name alone.
                        .accessibilityHidden(true)
                }
            }
            .foregroundStyle(style == .primary ? DS.Ink.p1 : DS.Ink.p3)
            .padding(.horizontal, 10)
            .frame(height: 24)
            .background {
                if style == .primary {
                    RoundedRectangle(cornerRadius: 5).fill(DS.Paper.raised)
                        .overlay(RoundedRectangle(cornerRadius: 5).strokeBorder(DS.Rule.hard, lineWidth: 0.5))
                }
            }
            .opacity(isEnabled ? 1 : 0.45)
        }
        .buttonStyle(.plainHit)
        .keyboardShortcut(keyboardShortcut)
        .help(ShortcutLabel.help(helpTitle ?? label, keyboardShortcut ?? keycap))
        // The system pointer style, not NSCursor push/pop: these buttons often
        // vanish on click (Cancel, Send), and a push without its pop leaves the
        // pointing hand stuck. A disabled button keeps the arrow.
        .pointerStyle(isEnabled ? .link : nil)
    }
}
