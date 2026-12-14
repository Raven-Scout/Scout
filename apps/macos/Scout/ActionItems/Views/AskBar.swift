import AppKit
import SwiftUI

/// The detail column owns one bar. Its page, including any pinned actions, gets the remaining height.
struct AskBar: ViewModifier {
    static let height: CGFloat = 48
    let scoutDirectory: URL
    @State private var focusReturn = DSFocusReturn()
    @FocusState private var focused: Bool

    func body(content: Content) -> some View {
        content
            .frame(maxWidth: .infinity, minHeight: 0, maxHeight: .infinity, alignment: .top)
            .environment(\.dsFocusReturn, focusReturn)
            .environment(\.askFieldFocused, focused)
            // Reserve the strip before placing the controls. Only the overlay reads the preference:
            // a new title or selection never writes state back into the view hosting the page.
            .padding(.bottom, Self.height)
            .overlayPreferenceValue(AskContextPreference.self, alignment: .bottom) { context in
                AskControls(context: context ?? .vault, scoutDirectory: scoutDirectory,
                            focus: $focused, focusReturn: focusReturn)
            }
    }
}

private struct AskControls: View {
    let context: AskContext
    let scoutDirectory: URL
    let focus: FocusState<Bool>.Binding
    let focusReturn: DSFocusReturn

    @AppStorage("briefingAgentLauncher") private var launcher = "code"
    @AppStorage("claudeCLIPath") private var claudeCLIPath = ""
    @AppStorage("cliTerminal") private var cliTerminal = CLITerminal.auto.rawValue
    @AppStorage("customLaunchCommand") private var customLaunchCommand = ""
    @Environment(\.promptSender) private var promptSender
    @Environment(\.askLauncher) private var askLauncher
    @State private var draft = ""
    @State private var sending = false
    @State private var confirmation: String?
    @State private var failure: String?

    var body: some View {
        HStack(spacing: 10) {
            Image(systemName: "sparkle")
                .font(DS.font(.headline))
                .foregroundStyle(DS.Accent.fill)
                .frame(width: 17, height: 17)
                .accessibilityHidden(true)
            if let chip = context.chip {
                Text(chip)
                    .dsTag(.mono, accentWash: true)
                    .help(chip)
            }
            VStack(alignment: .leading, spacing: 2) {
                TextField(context.placeholder, text: $draft)
                    .dsField(focus: focus, inline: true)
                    .dsFocusRing(focus.wrappedValue, cornerRadius: DS.fieldCornerRadius)
                    .accessibilityLabel("Ask Claude")
                    .help(ShortcutLabel.help("Ask Claude", AppShortcut.ask))
                    .onSubmit(send)
                    .onKeyPress(.escape) {
                        focus.wrappedValue = false
                        // Let the field editor finish resigning before giving the page its keys.
                        // Otherwise the pending focus clear can leave the window as first responder.
                        DispatchQueue.main.async {
                            guard let view = focusReturn.sink ?? focusReturn.previous else { return }
                            view.window?.makeFirstResponder(view)
                        }
                        return .handled
                    }
                if let failure {
                    Text(failure)
                        .font(DS.font(.caption))
                        .foregroundStyle(DS.Status.err)
                        .lineLimit(1)
                        .help(failure)
                } else if let confirmation {
                    Text(confirmation)
                        .font(DS.font(.caption))
                        .foregroundStyle(DS.Ink.p3)
                        .lineLimit(1)
                        .help(confirmation)
                        .task(id: confirmation) {
                            try? await Task.sleep(for: .seconds(2.5))
                            if !Task.isCancelled { self.confirmation = nil }
                        }
                }
            }
            .frame(minWidth: 160, maxWidth: .infinity, alignment: .leading)
            Text(ShortcutLabel.text(AppShortcut.ask))
                .font(DS.font(.caption2, .mono, weight: .medium))
                .foregroundStyle(DS.Ink.p3)
                .padding(.horizontal, 3)
                .padding(.vertical, 1)
                .overlay(RoundedRectangle(cornerRadius: 3).strokeBorder(DS.Rule.soft, lineWidth: 0.5))
                .fixedSize()
                .accessibilityHidden(true)
            AgentLauncherPicker(selection: $launcher, offersSession: context.session != nil)
            Button("Ask", action: send)
                .buttonStyle(.ds(.inkPrimary, size: .small))
                .fixedSize()
                .disabled(sending || !context.canSend(draft))
                .accessibilityIdentifier("ask-send")
        }
        .padding(.horizontal, 32)
        .frame(height: AskBar.height)
        // A shape-style background otherwise extends through the status inset, including in AX.
        .background(DS.Paper.raised, ignoresSafeAreaEdges: [])
        .overlay(alignment: .top) { EditorialRule(color: DS.Rule.hard) }
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("ask-bar")
        .background {
            Button("") {
                guard !focus.wrappedValue else { return }
                // Pages without a list can still give the keys back to their last control.
                let previous = NSApp.keyWindow?.firstResponder as? NSView
                focusReturn.previous = previous is NSTextView ? nil : previous
                focus.wrappedValue = true
            }
            .keyboardShortcut(AppShortcut.ask)
            .frame(width: 0, height: 0)
            .opacity(0)
            .dsContainerItem()
            .accessibilityHidden(true)
        }
    }

    private func send() {
        guard !sending, context.canSend(draft) else { return }
        let text = draft
        let cli = CLIConfig(claudePathOverride: claudeCLIPath, terminal: CLITerminal(rawValue: cliTerminal) ?? .auto,
                            customCommand: customLaunchCommand)
        let choice = AgentLauncher.choice(launcher, offersSession: context.session != nil)
        let destination = AgentLauncher(choice, directory: scoutDirectory, cli: cli)
        sending = true
        confirmation = nil
        failure = nil
        Task {
            defer { sending = false }
            var note: (body: String?, exists: Bool) = (nil, false)
            if case .actionItem(let task, _) = context {
                note = await TaskContextNote.launchContext(tag: task.shortPrefix, scoutDirectory: scoutDirectory,
                                                           usesReferences: destination.usesReferences)
            }
            guard let prompt = context.prompt(text, usesReferences: destination.usesReferences,
                                              contextNote: note.body, hasContextNote: note.exists) else { return }
            do {
                if let target = destination.target {
                    try await (askLauncher ?? ClaudeLauncher.launch)(target, prompt)
                    confirmation = "Sent to Claude"
                } else {
                    confirmation = try await (promptSender ?? BoardPromptSender.send)(
                        prompt, context.session, scoutDirectory, cli)
                }
                if draft == text { draft = "" }
            } catch {
                failure = "Couldn't send: \(error.localizedDescription)"
            }
        }
    }
}
