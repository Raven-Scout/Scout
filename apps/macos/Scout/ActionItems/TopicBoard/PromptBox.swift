import SwiftUI

/// The inline "What should Claude do?" box under a board row or a List card. Enter sends,
/// Escape cancels; after sending it shows where the note went, then closes.
struct PromptBox: View {
    let context: () -> String
    let session: String?
    let scoutDirectory: URL
    @Binding var isOpen: Bool
    /// Where the box starts from the left edge: a board row's text column by default, a list row passes its own.
    var leadingInset: CGFloat = 20
    /// Where the typed text lives while the page around the box is away (`PageDrafts`): the box starts from
    /// it, writes each change back, and clears it once sent or cancelled. Nil: the box keeps its own.
    var savedDraft: Binding<String>? = nil

    /// A Daily Briefing row uses the compact agent bar; other callers keep their note editor.
    var tag: String? = nil

    @AppStorage("briefingAgentLauncher") private var launcher = "cli"
    @AppStorage("claudeCLIPath")       private var claudeCLIPath: String = ""
    @AppStorage("cliTerminal")         private var cliTerminal: String = CLITerminal.auto.rawValue
    @AppStorage("customLaunchCommand") private var customLaunchCommand: String = ""
    /// Where a prompt goes: `BoardPromptSender.send` unless the environment names another (tests).
    @Environment(\.promptSender) private var promptSender
    @State private var draft = ""
    @State private var note: String?
    @State private var failure: String?
    /// A send is launching its terminal; a second Enter must not send twice.
    @State private var sending = false
    @FocusState private var focused: Bool

    var body: some View {
        HStack(spacing: tag == nil ? 6 : 8) {
            if let note {
                Text(note)
                    .font(DS.font(.body))
                    .foregroundStyle(DS.Ink.p3)
            } else {
                if let tag {
                    Image(systemName: "sparkle")
                        .font(DS.font(.headline))
                        .foregroundStyle(DS.Accent.fill)
                        .frame(width: 16, height: 16)
                        .accessibilityHidden(true)
                    Text("#\(tag)").dsTag(.mono, accentWash: true)
                        .fixedSize()
                }
                promptField
                    .onSubmit(send)
                    .onKeyPress(.escape) {
                        cancel()
                        return .handled
                    }
                    .task {
                        try? await Task.sleep(for: .milliseconds(50))
                        focused = true
                    }
                    .onAppear { if let savedDraft, draft.isEmpty { draft = savedDraft.wrappedValue } }
                    .onChange(of: draft) { _, text in savedDraft?.wrappedValue = text }
                if tag != nil {
                    launcherPicker
                    Button(action: send) {
                        HStack(spacing: 6) {
                            Text("Start")
                            Text(ShortcutLabel.text(.defaultAction))
                                .font(DS.font(.caption2, .mono, weight: .medium))
                                .padding(.horizontal, 4)
                                .overlay(RoundedRectangle(cornerRadius: 4)
                                    .strokeBorder(DS.Paper.raised.opacity(0.4), lineWidth: 0.5))
                                .accessibilityHidden(true)
                        }
                    }
                    .buttonStyle(.ds(.inkPrimary, size: .small))
                    .fixedSize()
                    .accessibilityIdentifier("briefing-agent-start")
                    .accessibilityLabel("Start")
                    .help(ShortcutLabel.help("Start", .defaultAction))
                    .disabled(sending)
                } else {
                    Button("Send", action: send)
                        .buttonStyle(.dsPrimary)
                        .disabled(sending || draft.trimmingCharacters(in: .whitespaces).isEmpty)
                    Button("Cancel") { cancel() }
                        .buttonStyle(.dsSecondary)
                }
                if let failure {
                    Text(failure)
                        .font(DS.font(.label))
                        .foregroundStyle(DS.Status.err)
                        .lineLimit(2)
                        .help(failure)
                }
            }
        }
        .font(DS.font(.body))
        .modifier(DSAgentBar(active: tag != nil, focused: focused))
        .padding(.leading, leadingInset)
        .padding(.trailing, 14)
        .padding(.top, 6)
        .padding(.bottom, 10)
        // While the field has the keys they are its own: the List must not
        // read ⌘↵ as Done on the current card, or Return as "open the card".
        .preference(key: CommentEditorFocusedKey.self, value: focused)
    }

    private var launcherLabel: String {
        switch launcher {
        case "session": "This action item's session"
        case "code": "Claude Desktop - new Claude Code session"
        case "chat": "Claude Desktop - new Chat"
        case "cowork": "Claude Desktop - new Cowork task"
        default: "Claude Code in a terminal"
        }
    }

    private var launcherPicker: some View {
        // Size the native picker by its selected label, rather than its longest menu entry.
        Text(launcherLabel)
            .padding(.horizontal, 18)
            .frame(height: DS.fieldHeight)
            .hidden()
            .accessibilityHidden(true)
            .overlay {
                Picker("Where to start the session", selection: $launcher) {
                    Text("This action item's session").tag("session")
                    Text("Claude Desktop - new Claude Code session").tag("code")
                    Text("Claude Code in a terminal").tag("cli")
                    Text("Claude Desktop - new Chat").tag("chat")
                    Text("Claude Desktop - new Cowork task").tag("cowork")
                }
                .labelsHidden()
                .pickerStyle(.menu)
                .frame(maxWidth: .infinity)
            }
            .font(DS.font(.label, weight: .medium))
            .fixedSize()
    }

    @ViewBuilder
    private var promptField: some View {
        if tag != nil {
            TextField("What should the agent do? Leave empty to just open the item.", text: $draft)
                .textFieldStyle(.plain)
                .focused($focused)
                .dsFont(.headline, .serif)
                .foregroundStyle(DS.Ink.p1)
                .frame(maxWidth: .infinity, alignment: .leading)
                .layoutPriority(1)
        } else {
            TextField("What should Claude do? Enter to send, Esc to cancel", text: $draft)
                .textFieldStyle(.roundedBorder)
                .focused($focused)
        }
    }

    /// Closes the box; what was typed goes with it.
    private func cancel() {
        savedDraft?.wrappedValue = ""
        isOpen = false
    }

    private func send() {
        let text = draft.trimmingCharacters(in: .whitespacesAndNewlines)
        guard (tag != nil || !text.isEmpty), !sending else { return }
        let cli = CLIConfig(
            claudePathOverride: claudeCLIPath,
            terminal: CLITerminal(rawValue: cliTerminal) ?? .auto,
            customCommand: customLaunchCommand
        )
        let prompt = text.isEmpty ? context() : BoardPromptSender.prompt(note: text, context: context())
        sending = true
        Task {
            defer { sending = false }
            do {
                if tag == nil || launcher == "session" {
                    note = try await (promptSender ?? BoardPromptSender.send)(prompt, session, scoutDirectory, cli)
                } else {
                    let target: ClaudeLauncher.Target
                    switch launcher {
                    case "cli": target = .cli(cwd: scoutDirectory, config: cli)
                    case "chat": target = .claudeDesktop(.chat)
                    case "cowork": target = .claudeDesktop(.cowork(folder: scoutDirectory))
                    default: target = .claudeDesktop(.code(folder: scoutDirectory))
                    }
                    try await ClaudeLauncher.launch(target: target, prompt: prompt)
                    note = "Sent to Claude"
                }
                failure = nil
                // Directly, as `cancel()` does: with the note shown the field is gone, and its `onChange`
                // would never write the empty text back, so the sent prompt would open again as a draft.
                savedDraft?.wrappedValue = ""
                draft = ""
                try? await Task.sleep(for: .seconds(2.5))
                isOpen = false
            } catch {
                failure = "Couldn't send: \(error.localizedDescription)"
            }
        }
    }
}

extension EnvironmentValues {
    /// Sends a prompt and says where it went, as `BoardPromptSender.send` does. Nil: that one.
    @Entry var promptSender: (@MainActor (String, String?, URL, CLIConfig) async throws -> String)? = nil
}
