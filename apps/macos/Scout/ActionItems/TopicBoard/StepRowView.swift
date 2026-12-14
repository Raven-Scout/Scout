import SwiftUI

/// One step on the topic board: a fixed-height two-line row that expands to
/// the step's detail, its sub-steps and the steps it blocks.
struct StepRowView: View {
    static let rowHeight: CGFloat = 50

    let step: BoardStep
    let topic: BoardTopic?
    let scoutDirectory: URL

    @AppStorage("topicBoard.open") private var openRaw: String = ""
    @State private var asking = false
    @Environment(\.actionItemDayFile) private var dayFile

    private var task: ActionTask { step.item.task }
    private var rootSession: String? { topic?.meta?.session }

    /// A Mine step without sub-steps shows its `- Action:`. Runs write one
    /// only when the title doesn't already say the next step, so a step
    /// without one gets no chip; its hover bubble still opens the prompt box.
    static func actionLabel(for step: BoardStep) -> String? {
        guard step.item.state == .mine, step.children.isEmpty else { return nil }
        return step.item.task.fields.action
    }

    private func prompt(usesReferences: Bool = true) async -> String {
        let note = await TaskContextNote.launchContext(tag: task.shortPrefix, scoutDirectory: scoutDirectory,
                                                       usesReferences: usesReferences)
        return BoardPrompt.step(step.item, topic: topic?.title, contextNote: note.body, dayFile: dayFile,
                                usesReferences: usesReferences, hasContextNote: note.exists)
    }

    static func expansionKey(_ key: String) -> String { "step:\(key)" }

    private var expanded: Binding<Bool> {
        let key = Self.expansionKey(step.item.key)
        return Binding(
            get: { BoardExpansion.contains(key, in: openRaw) },
            set: { openRaw = BoardExpansion.setting(key, open: $0, in: openRaw) }
        )
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            DisclosureRow(
                height: Self.rowHeight,
                label: "\(task.plainSubject), \(step.item.state.label)",
                expanded: expanded,
                onAsk: { asking = true }
            ) { _ in
                summary
            }
            if asking {
                PromptBox(
                    context: { await prompt() },
                    session: task.fields.session,
                    scoutDirectory: scoutDirectory,
                    isOpen: $asking,
                    fullContext: { await prompt(usesReferences: false) }
                )
            }
            if expanded.wrappedValue {
                StepDetailView(
                    task: task,
                    rootSession: rootSession,
                    prompt: { await prompt() },
                    fullContext: { await prompt(usesReferences: false) },
                    scoutDirectory: scoutDirectory
                )
                if !step.nested.isEmpty {
                    VStack(alignment: .leading, spacing: 0) {
                        ForEach(step.nested) { kid in
                            StepRowView(step: kid, topic: topic, scoutDirectory: scoutDirectory)
                        }
                    }
                    .padding(.leading, 22)
                    .overlay(alignment: .leading) {
                        Rectangle().fill(DS.Rule.soft).frame(width: 2).padding(.leading, 22)
                    }
                }
            }
        }
    }

    private var summary: some View {
        VStack(alignment: .leading, spacing: 1) {
            HStack(alignment: .top, spacing: 10) {
                // One line, cut at the end with the full title in the tooltip.
                // It used to scroll sideways, which hid most of a long title
                // with no sign there was more (UI audit C6).
                Text(task.plainSubject)
                    .font(DS.font(.body, weight: .medium))
                    .foregroundStyle(DS.Ink.p1)
                    .lineLimit(1)
                    .truncationMode(.tail)
                    .help(task.plainSubject)
                    .frame(maxWidth: .infinity, alignment: .leading)
                StepTagsView(step: step)
            }
            HStack(spacing: 6) {
                StateDot(state: step.item.state, size: 7)
                if let actionLabel = Self.actionLabel(for: step) {
                    ActionChip(label: actionLabel) { asking = true }
                }
                Group {
                    if task.summary.isEmpty {
                        Text(step.item.state.label)
                    } else {
                        // Bodies carry **bold**, `code` and [[links]]; render
                        // them as the List view's cards do.
                        InlineMarkdownText(task.summary)
                            .help(String(InlineMarkdownText.attributedString(for: task.summary).characters))
                    }
                }
                .lineLimit(1)
                .truncationMode(.tail)
            }
            .font(DS.font(.caption))
            .foregroundStyle(step.item.state == .blocked ? DS.Ink.p3 : step.item.state.color)
        }
    }
}
