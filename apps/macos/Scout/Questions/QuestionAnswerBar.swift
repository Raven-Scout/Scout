import SwiftUI

/// Which question's answer bar is open on a surface (the Questions page, the Daily Briefing's block), and
/// the answers typed so far. One bar is open at a time. A draft is kept per question when its bar closes
/// without a send, as a comment's is, and dropped when the question leaves the open list.
struct QuestionAnswerDrafts: Equatable {
    /// The question whose bar is open.
    private(set) var open: String?
    private var drafts: [String: CommentDraftState] = [:]

    /// - Parameter answering, draft: the bar open at first, and its text (tests start with one open).
    init(answering: String? = nil, draft: String = "") {
        open = answering
        if let answering, !draft.isEmpty { drafts[answering] = CommentDraftState(text: draft) }
    }

    subscript(id: String) -> CommentDraftState {
        get { drafts[id] ?? CommentDraftState() }
        set { drafts[id] = newValue.text.isEmpty ? nil : newValue }
    }

    /// The launcher's click: opens the question's bar, or closes it when it is the open one.
    mutating func toggle(_ id: String) {
        open = open == id ? nil : id
    }

    /// Closes the bar of `id`, or whichever is open.
    mutating func close(_ id: String? = nil) {
        if id == nil || open == id { open = nil }
    }

    /// After a re-read: a question that is no longer open (a run settled it, it was answered elsewhere)
    /// loses its bar and its draft.
    mutating func keep(openIn document: QuestionsDocument?) {
        if let id = open, !QuestionsListModel.isOpen(id, in: document) { open = nil }
        drafts = drafts.filter { QuestionsListModel.isOpen($0.key, in: document) }
    }
}

/// What the open row hands the answer bar: its draft, whether it is open, and how to send.
struct QuestionAnswerSource {
    let draft: Binding<CommentDraftState>
    /// False closes the bar (Escape, or a send that landed).
    let isOpen: Binding<Bool>
    /// Off while another write on the question runs.
    let enabled: Bool
    /// Sends the trimmed answer; nil when it landed, or the line to show under the field.
    let submit: @MainActor (String) async -> String?
    /// A click outside the bar closed it.
    let clickedOutside: () -> Void
}

/// Only the row whose bar is open publishes one, as `RowAgentAnchor`.
struct QuestionAnswerAnchor {
    /// The launcher: the row's quick actions, or its Answer chip. The bar sits 6 pt below it.
    let bounds: Anchor<CGRect>
    /// The whole row, which the bar spans.
    var row: Anchor<CGRect>?
    let source: QuestionAnswerSource
}

struct QuestionAnswerAnchorKey: PreferenceKey {
    static var defaultValue: [String: QuestionAnswerAnchor] { [:] }
    static func reduce(value: inout [String: QuestionAnswerAnchor], nextValue: () -> [String: QuestionAnswerAnchor]) {
        value.merge(nextValue(), uniquingKeysWith: { _, next in next })
    }
}

extension View {
    /// On a question's launcher: publishes where the answer bar goes while `source` is there (the bar is open).
    func questionAnswerLauncher(_ id: String, source: QuestionAnswerSource?) -> some View {
        background {
            if let source {
                Color.clear
                    .accessibilityHidden(true)
                    .anchorPreference(key: QuestionAnswerAnchorKey.self, value: .bounds) { anchor in
                        [id: QuestionAnswerAnchor(bounds: anchor, source: source)]
                    }
            }
        }
    }

    /// On a question's whole row, outside its launcher: the open bar spans it.
    func questionAnswerRow(_ id: String) -> some View {
        transformAnchorPreference(key: QuestionAnswerAnchorKey.self, value: .bounds) { anchors, anchor in
            anchors[id]?.row = anchor
        }
    }

    /// On the scroll view the questions sit in: draws the open question's answer bar over it, floating, so
    /// no row moves (`RowFloatingBar`, as the action items' comment bar).
    func questionAnswerBar(isListVisible: @escaping () -> Bool = { true }) -> some View {
        overlayPreferenceValue(QuestionAnswerAnchorKey.self, alignment: .topLeading) { anchors in
            QuestionAnswerOverlay(anchors: anchors, isListVisible: isListVisible)
        }
    }
}

/// The answer bar of the one open question: the comment bar's composer, saying "Answer".
struct QuestionAnswerOverlay: View {
    let anchors: [String: QuestionAnswerAnchor]
    var isListVisible: () -> Bool = { true }

    var body: some View {
        // One surface opens one bar at a time; two surfaces never share a scroll view.
        if isListVisible(), let entry = anchors.min(by: { $0.key < $1.key }) {
            bar(entry.key, entry.value.source, anchor: entry.value)
        }
    }

    private func bar(_ id: String, _ source: QuestionAnswerSource, anchor: QuestionAnswerAnchor) -> some View {
        RowFloatingBar(actions: anchor.bounds, row: anchor.row, identifier: QuestionsListModel.answerBarID(id),
                       launcherKeepsBar: true,
                       isActive: { source.isOpen.wrappedValue && isListVisible() },
                       dismiss: { how in
                           switch how {
                           case .escape: source.isOpen.wrappedValue = false
                           case .outsideClick: source.clickedOutside()
                           }
                       }) {
            RowComposerBar(style: .answer, draft: source.draft, isOpen: source.isOpen, enabled: source.enabled,
                           submit: source.submit)
                .id(id)
        }
    }
}
