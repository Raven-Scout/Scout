import Foundation

/// What Claude is told about an item when the reader types a note under its
/// row: the item's own context plus where it stands and what it waits on.
enum BoardPrompt {
    static func step(_ task: ActionTask, state: BoardState, contextNote: String? = nil) -> String {
        var out = ClaudeLauncher.prompt(for: task, contextNote: contextNote)
        out += "\n\nWhere it stands:\n" + standingLines(task, state: state).joined(separator: "\n")
        return out
    }

    static func standingLines(_ task: ActionTask, state: BoardState) -> [String] {
        let fields = task.fields
        return [
            "- State: \(state.label)",
            fields.depends.isEmpty ? nil : "- Waits on: " + fields.depends.map { "#\($0)" }.joined(separator: ", "),
            fields.session.map { "- Session: \($0)" },
        ].compactMap { $0 }
    }
}
