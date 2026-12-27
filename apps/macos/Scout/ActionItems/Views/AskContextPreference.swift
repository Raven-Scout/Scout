import SwiftUI

/// Only the visible page publishes a context. Leaving it restores the vault-wide prompt.
struct AskContextPreference: PreferenceKey {
    static var defaultValue: AskContext? { nil }
    static func reduce(value: inout AskContext?, nextValue: () -> AskContext?) {
        if let next = nextValue() { value = next }
    }
}

extension EnvironmentValues {
    /// The loaded daily action-items file's vault-relative path, passed through every layout to launchers.
    @Entry var actionItemDayFile: String? = nil
    @Entry var askFieldFocused: Bool = false
    /// A target-based launch override for in-process view tests. Nil uses the real launcher.
    /// The window's questions, for a question's page on a stack other than the Questions page's (the Daily
    /// Briefing's, Meetings'). Plain references: reading them observes nothing.
    @Entry var questionsService: QuestionsService? = nil
    @Entry var questionsWriter: QuestionsWriter? = nil
    @Entry var askLauncher: (@MainActor (ClaudeLauncher.Target, String) async throws -> Void)? = nil
}

/// Observe the editor's selection only on the Knowledge Base page. The overview has no note.
struct KnowledgeBaseAskContext: ViewModifier {
    @ObservedObject var service: KnowledgeBaseService

    private var context: AskContext? {
        guard let path = service.selectedPath,
              let node = KnowledgeBaseView.findNode(path: path, in: service.tree), node.isEditable else { return nil }
        return .note(title: node.displayName, path: node.relativePath)
    }

    func body(content: Content) -> some View {
        content.preference(key: AskContextPreference.self, value: context)
    }
}
