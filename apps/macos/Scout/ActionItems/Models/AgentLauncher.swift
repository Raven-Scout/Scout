import Foundation

/// A nil target routes through the action item's own session, including the board's automatic fallback.
struct AgentLauncher {
    let target: ClaudeLauncher.Target?

    let route: BoardPromptSender.Route
    let usesReferences: Bool

    static func choice(_ stored: String, offersSession: Bool) -> String {
        stored == "session" && !offersSession ? "code" : stored
    }

    static func label(for choice: String) -> String {
        switch choice {
        case "session": "This action item's session"
        case "cli": "Claude Code in a terminal"
        case "chat": "Claude Desktop - new Chat"
        case "cowork": "Claude Desktop - new Cowork task"
        default: "Claude Desktop - new Claude Code session"
        }
    }

    init(_ choice: String, directory: URL, cli: CLIConfig, session: String?,
         folderFor: @escaping @Sendable (String) -> URL? = { ClaudeSessionFolder.folder(forSessionID: $0) }) async {
        target = switch choice {
        case "session": nil
        case "cli": .cli(cwd: directory, config: cli)
        case "chat": .claudeDesktop(.chat)
        case "cowork": .claudeDesktop(.cowork(folder: directory))
        default: .claudeDesktop(.code(folder: directory))
        }
        if let target {
            route = .newSession
            usesReferences = target.usesReferences
        } else {
            // Resolve once so the prompt and the eventual resume use the same transcript folder.
            let resolved = await Task.detached(priority: .userInitiated) {
                let route = BoardPromptSender.route(for: session, folderFor: folderFor)
                return (route, route.usesReferences(in: directory))
            }.value
            route = resolved.0
            usesReferences = resolved.1
        }
    }
}
