import AppKit
import SwiftUI

/// Identity includes the launcher so switching bars on the same row replaces the editor and its focus.
nonisolated enum RowBar: Hashable {
    case agent(UUID)
    case comment(UUID)

    var rowID: UUID {
        switch self {
        case .agent(let id), .comment(let id): return id
        }
    }

    var accessibilityIdentifier: String {
        switch self {
        case .agent: return "briefing-row-agent-bar"
        case .comment: return "briefing-row-comment-bar"
        }
    }
}

extension EnvironmentValues {
    /// The list owns the single open row bar. Other PromptBox callers do not participate.
    @Entry var rowBar: Binding<RowBar?>? = nil
    /// Reads the list's current page state again when a deferred focus return runs.
    @Entry var rowBarCanReturnFocus: () -> Bool = { true }
    /// After a pointer open, the list takes the keys with the clicked row current.
    @Entry var rowBarFocusList: (UUID) -> Void = { _ in }
}

/// Only the open row publishes an anchor. Resolving it in the viewport follows scrolling without
/// writing geometry into observed state or putting the bar inside any row's clipping surface.
struct RowAgentAnchor {
    let bounds: Anchor<CGRect>
    /// The whole row, set by the row's outer surface; the bar spans it. Nil falls back to the fixed width.
    var row: Anchor<CGRect>?
    let task: ActionTask
    let kind: ActionSection.Kind
    let scoutDirectory: URL
    let onLaunchError: (String?) -> Void
    let addComment: @MainActor (String) async -> String?
    var dayFile: String? = nil
}

struct RowAgentAnchorKey: PreferenceKey {
    static var defaultValue: [UUID: RowAgentAnchor] { [:] }
    static func reduce(value: inout [UUID: RowAgentAnchor], nextValue: () -> [UUID: RowAgentAnchor]) {
        value.merge(nextValue(), uniquingKeysWith: { _, next in next })
    }
}

/// Attached outside the ScrollView, above all its rows and section headings. This stays in the same
/// focus hierarchy as the list; no popover or separate key window competes with the prompt's field.
struct RowAgentOverlay: View {
    @Binding var active: RowBar?
    let anchors: [UUID: RowAgentAnchor]
    var isListVisible: () -> Bool = { true }

    // Keep drafts across dismissals and row reordering, scoped to the daily action-items file like Ask.
    @State private var drafts: [AskContext.DraftKey: CommentDraftState] = [:]

    var body: some View {
        // Only overlay content is conditional. There is no geometry reader, hit target, field or focus
        // handler when closed or under a page, and this view never contains the list itself.
        if isListVisible(), let bar = active, let row = anchors[bar.rowID] {
            GeometryReader { geometry in
                let actions: CGRect = geometry[row.bounds]
                let viewport: CGSize = geometry.size
                let rowFrame: CGRect? = row.row.map { geometry[$0] }
                let visible = actions.intersects(CGRect(origin: .zero, size: viewport))
                // Keep the draft mounted while scrolling. Escape still works without a focused field.
                RowAgentBarLayout(actions: actions, row: rowFrame) {
                    floatingBar(bar, row: row, actions: actions, rowFrame: rowFrame, viewport: viewport)
                }
                .opacity(visible ? 1 : 0)
                .disabled(!visible)
                .allowsHitTesting(visible)
                .accessibilityHidden(!visible)
                .background {
                    if !visible {
                        Button("") { if active == bar { active = nil } }
                            .keyboardShortcut(.cancelAction)
                            .frame(width: 0, height: 0)
                            .opacity(0)
                            .dsContainerItem()
                            .accessibilityHidden(true)
                    }
                }
            }
        }
    }

    private func floatingBar(_ bar: RowBar, row: RowAgentAnchor, actions: CGRect, rowFrame: CGRect?,
                             viewport: CGSize) -> some View {
        let open: Binding<Bool> = Binding(get: { active == bar }, set: { open in
            if !open, active == bar { active = nil }
        })
        return editor(bar, row: row, open: open)
            .id(bar)
            .onKeyPress(.escape) {
                open.wrappedValue = false
                return .handled
            }
            .background {
                RowAgentOutsideClick(actions: actions, row: rowFrame, viewport: viewport,
                                     isActive: { active == bar && isListVisible() }) {
                    open.wrappedValue = false
                }
            }
            .accessibilityElement(children: .contain)
            .accessibilityIdentifier(bar.accessibilityIdentifier)
    }

    @ViewBuilder
    private func editor(_ bar: RowBar, row: RowAgentAnchor, open: Binding<Bool>) -> some View {
        switch bar {
        case .agent:
            PromptBox(context: {
                await TaskActionsView.agentContext(row.task, kind: row.kind, scoutDirectory: row.scoutDirectory,
                                                   dayFile: row.dayFile)
            }, session: row.task.fields.session, scoutDirectory: row.scoutDirectory,
               isOpen: open, leadingInset: 0, tag: row.task.shortPrefix, onLaunchError: row.onLaunchError,
               isFloatingRowBar: true, fullContext: {
                   await TaskActionsView.agentContext(row.task, kind: row.kind, scoutDirectory: row.scoutDirectory,
                                                      dayFile: row.dayFile, usesReferences: false)
               })
        case .comment:
            let key = AskContext.actionItem(task: row.task, dayFile: row.dayFile).draftKey
            RowCommentBar(draft: Binding(
                get: { drafts[key] ?? CommentDraftState() },
                set: { drafts[key] = $0.text.isEmpty ? nil : $0 }
            ), isOpen: open, addComment: row.addComment)
        }
    }
}

private struct RowCommentBar: View {
    @Binding var draft: CommentDraftState
    @Binding var isOpen: Bool
    let addComment: @MainActor (String) async -> String?
    @Environment(\.actionItemsWritesEnabled) private var writesEnabled
    @FocusState private var focused: Bool
    @State private var failure: String?

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 8) {
                Image(systemName: "text.bubble")
                    .font(DS.font(.headline))
                    .foregroundStyle(DS.Accent.fill)
                    .frame(width: 16, height: 16)
                    .accessibilityHidden(true)
                TextField("Add a comment", text: $draft.text)
                    .dsField(focus: $focused, inline: true)
                    .accessibilityIdentifier("briefing-row-comment-field")
                    .onSubmit(send)
                    .onKeyPress(.escape) {
                        isOpen = false
                        return .handled
                    }
                    .disabled(draft.submitting || !writesEnabled)
                    .task {
                        try? await Task.sleep(for: .milliseconds(50))
                        if !Task.isCancelled, isOpen { focused = true }
                    }
                EditorialActionButton("Comment", style: .primary, keycap: .defaultAction, action: send)
                    .fixedSize()
                    .accessibilityIdentifier("briefing-row-comment-send")
                    .disabled(!writesEnabled || !draft.canSubmit)
            }
            if let failure {
                Text(failure)
                    .font(DS.font(.caption))
                    .foregroundStyle(DS.Status.err)
                    .fixedSize(horizontal: false, vertical: true)
                    .textSelection(.enabled)
            }
        }
        .modifier(DSAgentBar(active: true, focused: focused))
        .contentShape(Rectangle())
        .onTapGesture { if isOpen { focused = true } }
    }

    private func send() {
        guard isOpen, writesEnabled, let text = draft.beginSubmit() else { return }
        Task { @MainActor in
            let error = await addComment(text)
            draft.finishSubmit(succeeded: error == nil)
            guard isOpen else { return }
            if let error {
                failure = error
                focused = true
            } else {
                isOpen = false
            }
        }
    }
}

/// The prototype's .rap is 560 wide, inside 10-point side padding and a 1-point border. Its pop() shifts
/// left by 190, then quick('agent') shifts another 330: left = agent button left - 520. That puts the
/// bar's trailing edge 34 points past the 28-point button. Clamp to this viewport with an 8-point margin
/// (the prototype's 220 left boundary is 8 past its 212-point sidebar). Below is button bottom + 6.
/// At the viewport bottom we flip above instead of moving any list content.
/// The owner asked for the prompt to have the row's full width: when the row's frame is known the bar
/// spans it edge to edge (clamped to the viewport margin) and the fixed width is only the fallback.
struct RowAgentBarLayout: Layout {
    let actions: CGRect
    var row: CGRect?
    static let width: CGFloat = 582
    static let margin: CGFloat = 8
    static let gap: CGFloat = 6

    static func barWidth(in viewport: CGSize) -> CGFloat {
        min(width, max(0, viewport.width - 2 * margin))
    }

    static func span(actions: CGRect, row: CGRect?, viewport: CGSize) -> (x: CGFloat, width: CGFloat) {
        if let row {
            let minX = max(margin, row.minX), maxX = min(viewport.width - margin, row.maxX)
            if maxX > minX { return (minX, maxX - minX) }
        }
        let width = barWidth(in: viewport)
        return (min(max(margin, actions.maxX - 28 - 520), max(margin, viewport.width - margin - width)), width)
    }

    static func frame(actions: CGRect, row: CGRect? = nil, viewport: CGSize, height: CGFloat) -> CGRect {
        let (x, width) = span(actions: actions, row: row, viewport: viewport)
        let below = actions.maxY + gap
        let y = below + height <= viewport.height - margin ? below : actions.minY - gap - height
        return CGRect(x: x, y: max(margin, y), width: width, height: height)
    }

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout Void) -> CGSize {
        CGSize(width: proposal.width ?? 0, height: proposal.height ?? 0)
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout Void) {
        guard let bar = subviews.first else { return }
        let width = Self.span(actions: actions, row: row, viewport: bounds.size).width
        let size = bar.sizeThatFits(ProposedViewSize(width: width, height: nil))
        let frame = Self.frame(actions: actions, row: row, viewport: bounds.size, height: size.height)
        bar.place(at: CGPoint(x: bounds.minX + frame.minX, y: bounds.minY + frame.minY),
                  anchor: .topLeading, proposal: ProposedViewSize(width: frame.width, height: frame.height))
    }
}

/// The prototype's bscroll click handler does not prevent or stop the click: outside clicks dismiss
/// and still reach their destination, including another row's agent button. A local monitor preserves
/// that behavior without a hit-testing scrim over the list. Native picker menus have a different window.
private struct RowAgentOutsideClick: NSViewRepresentable {
    let actions: CGRect
    let row: CGRect?
    let viewport: CGSize
    let isActive: () -> Bool
    let dismiss: () -> Void

    func makeNSView(context: Context) -> WatchView { WatchView(configuration: self) }
    func updateNSView(_ view: WatchView, context: Context) { view.configuration = self }
    static func dismantleNSView(_ view: WatchView, coordinator: ()) { view.stop() }

    final class WatchView: NSView {
        var configuration: RowAgentOutsideClick
        nonisolated(unsafe) private var monitor: Any?

        init(configuration: RowAgentOutsideClick) {
            self.configuration = configuration
            super.init(frame: .zero)
        }

        required init?(coder: NSCoder) { nil }
        deinit { if let monitor { NSEvent.removeMonitor(monitor) } }
        override var isFlipped: Bool { true }
        override func hitTest(_ point: NSPoint) -> NSView? { nil }
        override func isAccessibilityElement() -> Bool { false }

        override func viewDidMoveToWindow() {
            super.viewDidMoveToWindow()
            stop()
            guard window != nil else { return }
            monitor = NSEvent.addLocalMonitorForEvents(matching: .leftMouseDown) { [weak self] event in
                self?.observedMouseDown(event)
                return event
            }
        }

        private func observedMouseDown(_ event: NSEvent) {
            guard configuration.isActive(), event.window === window else { return }
            let point: CGPoint = convert(event.locationInWindow, from: nil)
            let bar: CGRect = RowAgentBarLayout.frame(actions: configuration.actions, row: configuration.row,
                                                      viewport: configuration.viewport, height: bounds.height)
            let inViewport = CGPoint(x: point.x - bounds.minX + bar.minX,
                                     y: point.y - bounds.minY + bar.minY)
            // Header, rail and pushed pages are outside this catcher's domain. The bar's background is
            // flipped like SwiftUI, so both coordinates run down from the viewport's top edge.
            guard CGRect(origin: .zero, size: configuration.viewport).contains(inViewport),
                  !bounds.contains(point) else { return }
            configuration.dismiss()
        }

        func stop() {
            if let monitor { NSEvent.removeMonitor(monitor) }
            monitor = nil
        }
    }
}
