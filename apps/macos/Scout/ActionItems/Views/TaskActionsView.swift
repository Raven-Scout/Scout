import SwiftUI

/// The action item page's bar shows Done and Snooze or Reopen with keycaps, and Copy at the far end.
struct TaskActionsView: View {
    let task: ActionTask
    let kind: ActionSection.Kind
    let displayedDate: Date
    let scoutDirectory: URL
    let onOp: @MainActor (WriteOp) async -> Void
    /// A write the page sent is in flight: Done, Reopen and Snooze are off until it lands.
    var busy = false
    /// Whether Snooze's popover is open, so the page's S key opens the same popover.
    let snoozeShown: Binding<Bool>
    /// An earlier day keeps only Copy after the page's read-only line.
    var writeControls = true

    @State private var didCopy = false
    @State private var copyResetTask: Task<Void, Never>?
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    /// Copy remains available when the engine check fails.
    @Environment(\.actionItemsWritesEnabled) private var writesEnabled

    var body: some View {
        HStack(spacing: 8) {
            if writeControls {
                if task.done {
                    EditorialActionButton("Reopen", systemImage: "arrow.uturn.backward", style: .primary,
                                          keycap: AppShortcut.reopen) {
                        Task { await onOp(Self.reopen(task)) }
                    }
                    .disabled(!writesEnabled || busy)
                } else {
                    EditorialActionButton("Done", systemImage: "checkmark", style: .primary,
                                          keycap: AppShortcut.markDone, help: "Mark done") {
                        Task { await onOp(Self.markDone(task)) }
                    }
                    .disabled(!writesEnabled || busy)
                    EditorialActionButton("Snooze", systemImage: "moon.zzz", keycap: AppShortcut.snooze) {
                        snoozeShown.wrappedValue = true
                    }
                    .disabled(!writesEnabled || busy)
                    .popover(isPresented: snoozeShown) {
                        SnoozePopoverView(sourceDate: displayedDate) { target in
                            await onOp(Self.snooze(task, until: target, kind: kind))
                            snoozeShown.wrappedValue = false
                        } onCancel: {
                            snoozeShown.wrappedValue = false
                        }
                    }
                }
            }
            Spacer(minLength: 12)
            copyMenu
        }
    }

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
                // Named by an icon-only Label's title, not `.accessibilityLabel`: on
                // macOS 27 that modifier left a menu button reading its symbol's own
                // name as its label (#1024).
                Label("Copy format", systemImage: "chevron.down").labelStyle(.iconOnly)
                    .font(DS.font(.micro))
                    .foregroundStyle(DS.Ink.p4)
                    .padding(.horizontal, 6)
                    .frame(height: 24)
                    .contentShape(Rectangle())
            }
            .menuStyle(.borderlessButton)
            .menuIndicator(.hidden)
            .fixedSize()
            .help("Choose a copy format")
        }
        .keyWindowPointingHand()
    }

    // MARK: - What each action does, shared by the page's bar and a List row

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
    static func agentContext(_ task: ActionTask, kind: ActionSection.Kind, scoutDirectory: URL,
                             dayFile: String? = nil, usesReferences: Bool = true) async -> String {
        let note = await TaskContextNote.launchContext(tag: task.shortPrefix, scoutDirectory: scoutDirectory,
                                                       usesReferences: usesReferences)
        return BoardPrompt.step(task, state: ActionItemRow.plainState(task, kind: kind),
                                contextNote: note.body, dayFile: dayFile,
                                usesReferences: usesReferences, hasContextNote: note.exists)
    }

    /// Puts one action item on the clipboard in `format`. Also a row's Copy and its context menu's.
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
