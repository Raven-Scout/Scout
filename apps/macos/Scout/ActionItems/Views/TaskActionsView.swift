import SwiftUI

/// Editorial action row — flat buttons, thin hairline border on the primary
/// action, a muted chevron shortcut hint. Mirrors the handoff bundle's
/// `.act / .act.primary` language.
struct TaskActionsView: View {
    let task: ActionTask
    let kind: ActionSection.Kind
    let displayedDate: Date
    let scoutDirectory: URL
    /// The key Done binds, and shows as its keycap: ⌘↵ on the keyboard-current
    /// card while no comment editor has focus, else nil (UI audit #42).
    var doneShortcut: KeyboardShortcut? = nil
    let onOp: @MainActor (WriteOp) async -> Void
    /// The action item page's, on a day that takes writes: a "Start an agent session" button. The page shows
    /// the launch menu as an icon either way.
    var startAgent: (() -> Void)? = nil
    /// The action item page's: whether Snooze's popover is open, so its S key opens the same popover. When
    /// set, Done, Snooze and Reopen show the page's keys (`ActionItemPageKeys`) and Copy sits at the far end,
    /// as the page's bar lays it out.
    var snoozeShown: Binding<Bool>? = nil
    /// The page's on an earlier day: no write controls, only the agent and Copy, after the page's own
    /// read-only line (the prototype's `.pastnote`).
    var writeControls = true

    @State private var ownSnoozeShown = false
    @State private var launchError: String?
    @State private var didCopy = false
    @State private var copyResetTask: Task<Void, Never>?
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    /// Off while the engine check fails; Launch and Copy still work.
    @Environment(\.actionItemsWritesEnabled) private var writesEnabled

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            HStack(spacing: 4) {
                if !writeControls {
                    EmptyView()
                } else if task.done {
                    EditorialActionButton("Reopen", systemImage: "arrow.uturn.backward",
                                          style: onPage ? .primary : .plain,
                                          keycap: onPage ? AppShortcut.reopen : nil) {
                        Task { await onOp(Self.reopen(task)) }
                    }
                    .disabled(!writesEnabled)
                } else {
                    EditorialActionButton("Done", systemImage: "checkmark", style: .primary,
                                          keyboardShortcut: doneShortcut,
                                          keycap: onPage ? AppShortcut.markDone : nil,
                                          help: onPage ? "Mark done" : nil) {
                        Task { await onOp(Self.markDone(task)) }
                    }
                    .disabled(!writesEnabled)
                    EditorialActionButton("Snooze", systemImage: "moon.zzz",
                                          keycap: onPage ? AppShortcut.snooze : nil) {
                        showingSnooze.wrappedValue = true
                    }
                    .disabled(!writesEnabled)
                    .popover(isPresented: showingSnooze) {
                        SnoozePopoverView(sourceDate: displayedDate) { target in
                            await onOp(Self.snooze(task, until: target, kind: kind))
                            showingSnooze.wrappedValue = false
                        } onCancel: {
                            showingSnooze.wrappedValue = false
                        }
                    }
                    if !onPage {
                        LaunchClaudeMenu(task: task, scoutDirectory: scoutDirectory, launchError: $launchError)
                    }
                }
                if onPage {
                    Spacer(minLength: 12)
                    // As on a card: the launch menu for an open action item, on an earlier day too.
                    if !task.done {
                        if let startAgent {
                            EditorialActionButton("Start an agent session", systemImage: "sparkles",
                                                  help: "Tell Claude what to do about this action item",
                                                  action: startAgent)
                        }
                        LaunchClaudeMenu(task: task, scoutDirectory: scoutDirectory, style: .icon,
                                         launchError: $launchError)
                    }
                }
                copyMenu
            }
            if let launchError {
                Text(launchError)
                    .font(DS.font(.caption))
                    .foregroundStyle(DS.Status.err)
            }
        }
    }

    /// On the action item page's bar (`snoozeShown` set) rather than in a card.
    private var onPage: Bool { snoozeShown != nil }

    private var showingSnooze: Binding<Bool> { snoozeShown ?? $ownSnoozeShown }

    /// Split control mirroring `LaunchClaudeMenu`: the primary button copies
    /// full context; the chevron is a real menu hit-region for the other
    /// formats. A `Menu(primaryAction:)` with a hidden indicator would make a
    /// click on the drawn chevron copy instead of opening the menu.
    private var copyMenu: some View {
        HStack(spacing: 0) {
            Button {
                copyTaskPrompt(format: .fullContext)
            } label: {
                HStack(spacing: 5) {
                    Image(systemName: didCopy ? "checkmark" : "doc.on.doc")
                        .font(DS.font(.caption2))
                        .contentTransition(reduceMotion ? .identity : .symbolEffect(.replace))
                    Text(didCopy ? "Copied" : "Copy")
                        .font(DS.font(.caption, weight: .medium))
                }
                .foregroundStyle(didCopy ? DS.Status.ok : DS.Ink.p3)
                .padding(.leading, 10)
                .padding(.trailing, 4)
                .frame(height: 24)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plainHit)
            .help("Copy full context to the clipboard")
            .accessibilityLabel(didCopy ? "Copied action-item context" : "Copy action-item context")

            Menu {
                ForEach(ClaudeLauncher.CopyFormat.allCases) { format in
                    Button {
                        copyTaskPrompt(format: format)
                    } label: {
                        Label(format.label, systemImage: format.systemImage)
                    }
                }
            } label: {
                Image(systemName: "chevron.down")
                    .font(DS.font(.micro))
                    .foregroundStyle(DS.Ink.p4)
                    .padding(.horizontal, 6)
                    .frame(height: 24)
                    .contentShape(Rectangle())
            }
            .menuStyle(.borderlessButton)
            .accessibilityLabel("Copy format")
            .menuIndicator(.hidden)
            .fixedSize()
            .help("Choose a copy format")
        }
        .keyWindowPointingHand()
    }

    // MARK: - What each action does, shared by the page's bar, a card and a List row

    static func markDone(_ task: ActionTask) -> WriteOp {
        .markDone(subject: task.matchableSubject, shortPrefix: task.shortPrefix)
    }

    static func reopen(_ task: ActionTask) -> WriteOp {
        .reopen(subject: task.matchableSubject, shortPrefix: task.shortPrefix)
    }

    /// `kind` is where the action item sits, so the engine's marker keeps its priority (`--from-kind`).
    static func snooze(_ task: ActionTask, until: Date, kind: ActionSection.Kind) -> WriteOp {
        .snooze(subject: task.matchableSubject, shortPrefix: task.shortPrefix, until: until, fromKind: kind.rawValue)
    }

    /// What "Start an agent session" tells Claude about the action item: its row, where it stands, and its
    /// context note. Read when the note is sent, not when the row is drawn.
    static func agentContext(_ task: ActionTask, kind: ActionSection.Kind, scoutDirectory: URL) -> String {
        BoardPrompt.step(task, state: TaskCardView.plainState(task, kind: kind),
                         contextNote: TaskContextNote.load(tag: task.shortPrefix, scoutDirectory: scoutDirectory))
    }

    /// Puts one action item on the clipboard in `format`. Also the card's
    /// context menu Copy.
    static func copy(_ task: ActionTask, format: ClaudeLauncher.CopyFormat, scoutDirectory: URL) {
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(
            ClaudeLauncher.prompt(
                for: task, format: format,
                contextNote: TaskContextNote.load(tag: task.shortPrefix, scoutDirectory: scoutDirectory)
            ),
            forType: .string
        )
    }

    private func copyTaskPrompt(format: ClaudeLauncher.CopyFormat) {
        Self.copy(task, format: format, scoutDirectory: scoutDirectory)
        didCopy = true
        // Cancel the previous reset so a rapid second copy keeps its
        // confirmation for the full 1.5 s instead of being snapped back
        // by the first click's sleeper.
        copyResetTask?.cancel()
        copyResetTask = Task { @MainActor in
            try? await Task.sleep(for: .seconds(1.5))
            guard !Task.isCancelled else { return }
            didCopy = false
        }
    }
}
