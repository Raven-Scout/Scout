import Foundation
import AppKit

/// Launches an interactive Claude session seeded with the context of an
/// action item. Two target families are supported — a Claude Code CLI session
/// (target is configurable in Settings: Auto prefers Ghostty/tmux and falls
/// back to Terminal.app; Terminal.app, iTerm2, and a custom command are also
/// supported), or Claude Desktop (a new Claude Code session in the Code tab,
/// the main chat, or a Cowork task).
///
/// The launch prompt is copied to the clipboard so the user can paste it
/// with Cmd+V if the platform drops the prefilled prompt.
enum ClaudeLauncher {
    enum CopyFormat: String, CaseIterable, Identifiable {
        case fullContext
        case concise
        case markdownChecklist

        var id: String { rawValue }

        var label: String {
            switch self {
            case .fullContext:       return "Full context"
            case .concise:           return "Concise"
            case .markdownChecklist: return "Markdown checklist"
            }
        }

        var systemImage: String {
            switch self {
            case .fullContext:       return "doc.text"
            case .concise:           return "text.alignleft"
            case .markdownChecklist: return "checklist"
            }
        }
    }

    enum DesktopMode {
        /// `claude://claude.ai/new` — main chat. Reliably opens a fresh chat
        /// with the prompt prefilled from any screen.
        case chat
        /// `claude://cowork/new` — a new Cowork task, prefilled with the
        /// prompt, with `folder` attached as the task's folder (Raven-Scout/Scout#292; the
        /// same `folder` parameter Claude Desktop's own "Send to Claude"
        /// service uses).
        case cowork(folder: URL)
        /// `claude://code/new` — new Claude Code session in the Code tab,
        /// prefilled with the prompt. `folder` becomes the session's working
        /// directory; Claude Desktop shows a one-time trust confirmation for
        /// folders adopted via deep link.
        case code(folder: URL)
    }

    enum Target {
        case cli(cwd: URL, config: CLIConfig)
        case claudeDesktop(DesktopMode)

        /// Whether the session can read the vault, so the prompt may point at files instead of pasting them.
        /// Cowork is given the vault as its folder; a Chat has no folder.
        var usesReferences: Bool {
            switch self {
            case .cli, .claudeDesktop(.code), .claudeDesktop(.cowork): true
            case .claudeDesktop(.chat): false
            }
        }
    }

    /// Why a CLI session is being opened. An action item starts a fresh
    /// `claude` with its context on the clipboard; resume reopens an existing
    /// session (`claude --resume <id>`) and leaves the clipboard alone.
    /// `nonisolated`: the tmux launch builds its argv off the main thread.
    nonisolated enum CLIPurpose: Equatable, Sendable {
        case actionItem
        case resume(cliSessionID: String)

        var arguments: [String] {
            switch self {
            case .actionItem:              return []
            case .resume(let cliSessionID): return ["--resume", cliSessionID]
            }
        }
    }

    /// `nonisolated` so the off-main launch steps (`runAppleScript` from a
    /// detached task) can throw it and callers anywhere can read its text.
    nonisolated enum LaunchError: LocalizedError, Equatable {
        /// Thrown by `GhosttyLauncher`; `.auto` falls back to Terminal.app instead.
        case ghosttyNotInstalled
        /// macOS refused to open or bring forward Ghostty.
        case ghosttyLaunchFailed(String)
        /// System Events refused to type into another app: Scout lacks
        /// Accessibility permission.
        case accessibilityDenied
        /// macOS refused to let Scout control another app (AppleScript error
        /// -1743): Scout lacks Automation permission for it.
        case automationDenied(String)
        case claudeDesktopNotInstalled
        case claudeCLINotFound
        case scriptWriteFailed(String)
        case urlBuildFailed
        case iterm2NotInstalled
        case terminalLaunchFailed(String)
        case customCommandEmpty

        /// The System Settings pane that fixes this error, if one does.
        var settingsURL: URL? {
            switch self {
            case .accessibilityDenied:
                return URL(string: "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility")
            case .automationDenied:
                return URL(string: "x-apple.systempreferences:com.apple.preference.security?Privacy_Automation")
            default:
                return nil
            }
        }

        var errorDescription: String? {
            switch self {
            case .ghosttyNotInstalled:
                return "Ghostty.app isn't installed. Install it from https://ghostty.org, or pick a different terminal in Settings."
            case .ghosttyLaunchFailed(let msg):
                return "Couldn't open Ghostty: \(msg)"
            case .accessibilityDenied:
                return "Scout isn't allowed to type into Ghostty. Turn on Scout in System Settings ▸ Privacy & Security ▸ Accessibility, then try again."
            case .automationDenied(let msg):
                return "Scout isn't allowed to control the terminal (\(msg)). Turn on Scout in System Settings ▸ Privacy & Security ▸ Automation, then try again."
            case .claudeDesktopNotInstalled:
                return "Claude.app isn't installed. Download Claude Desktop from https://claude.ai/download to use this option."
            case .claudeCLINotFound:
                return "Couldn't find the `claude` CLI. Install it from https://claude.com/claude-code or run `which claude` from a terminal to confirm it's on your PATH."
            case .scriptWriteFailed(let msg):
                return "Couldn't prepare Claude launch helper: \(msg)"
            case .urlBuildFailed:
                return "Couldn't build claude:// URL."
            case .iterm2NotInstalled:
                return "iTerm2 isn't installed. Install it from https://iterm2.com or pick a different terminal in Settings."
            case .terminalLaunchFailed(let msg):
                return "Couldn't open the terminal: \(msg). If this is a permissions error, grant Scout access under System Settings → Privacy & Security → Automation."
            case .customCommandEmpty:
                return "Custom command is selected but empty. Add a launch command in Settings (use {cwd} and {claude})."
            }
        }
    }

    /// Async so the window never hangs on a launch: finding `claude` through
    /// a login shell and asking tmux for a session run off the main thread,
    /// and a Ghostty launch reports its failure here instead of to the log.
    static func launch(target: Target, prompt: String) async throws {
        // Clipboard is the universal fallback. Ghostty's tmux-based flow
        // needs it for ⌘V into the claude TUI; the Claude Desktop URL-prefill
        // sometimes drops the `q` param during screen transitions, and the
        // clipboard lets the user recover with ⌘A ⌘V.
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(prompt, forType: .string)

        switch target {
        case .cli(let cwd, let config):  try await launchCLI(cwd: cwd, config: config, purpose: .actionItem)
        case .claudeDesktop(let mode):   try launchClaudeDesktop(prompt: prompt, mode: mode)
        }
    }

    /// Reopen an existing Claude Code session in the configured terminal:
    /// `claude --resume <cliSessionID>` run from `cwd`. Unlike `launch`, this
    /// does not touch the clipboard.
    static func resume(cliSessionID: String, cwd: URL, config: CLIConfig) async throws {
        try await launchCLI(cwd: cwd, config: config, purpose: .resume(cliSessionID: cliSessionID))
    }

    /// Build the prompt text for a task — subject, plus body, recent
    /// comments, and any deep links. `contextNote` is the body of the item's
    /// `action-items/context/<TAG>.md` note, loaded by the caller at the
    /// moment of the action (see `TaskContextNote`).
    static func prompt(for task: ActionTask, contextNote: String? = nil) -> String {
        prompt(for: task, format: .fullContext, contextNote: contextNote)
    }

    /// Vault-scoped sessions read the source files themselves. Copy keeps using `prompt`.
    /// What an action item's prompt opens with when the reader typed nothing: the request itself.
    static let defaultAsk = "Help me make progress on this action item"
    /// What it opens with under a typed note: the note is the request, so this only names the subject.
    static let subjectLead = "This is about the action item"

    /// An action item's prompt as context under a typed note: the same text, opening with `subjectLead`.
    static func asContext(_ prompt: String) -> String {
        prompt.hasPrefix(defaultAsk + ":") ? subjectLead + prompt.dropFirst(defaultAsk.count) : prompt
    }

    static func referencePrompt(for task: ActionTask, dayFile: String?, hasContextNote: Bool) -> String {
        guard let tag = task.shortPrefix else { return prompt(for: task) }
        let source = dayFile ?? "today's file in \(VaultLayout.actionItemsDir)/"
        var lines = [
            "\(defaultAsk): [#\(tag)] \(subjectLine(for: task))",
            "",
            "Read these in this vault before you start:",
            "- The action item: \(source), the line tagged [#\(tag)]",
        ]
        let contextNote = "\(VaultLayout.contextNotesDir)/\(tag).md"
        if hasContextNote {
            lines.append("- Its context note: \(contextNote)")
        }
        lines += task.deepLinks.compactMap { link in
            // A note in the vault goes by its path, which the session can read; an Obsidian link is for a person.
            if case .entity(let path, _) = link {
                let file = (path as NSString).pathExtension.isEmpty ? path + ".md" : path
                return file == contextNote ? nil : "- \(link.displayLabel): \(file)"
            }
            return link.openURL.map { "- \(link.displayLabel): \($0.absoluteString)" }
        }
        return lines.joined(separator: "\n")
    }

    /// A Chat cannot read vault references. Untagged action items keep their full content too.
    static func launchPrompt(for task: ActionTask, dayFile: String?, contextNote: String?,
                             usesReferences: Bool = true, hasContextNote: Bool? = nil) -> String {
        guard usesReferences, task.shortPrefix != nil else { return prompt(for: task, contextNote: contextNote) }
        return referencePrompt(for: task, dayFile: dayFile, hasContextNote: hasContextNote ?? (contextNote != nil))
    }

    static func prompt(for task: ActionTask, format: CopyFormat, contextNote: String? = nil) -> String {
        switch format {
        case .fullContext:
            return "\(defaultAsk):\n\n"
                + fullContextBody(for: task, contextNote: contextNote)
        case .concise:
            return conciseBody(for: task)
        case .markdownChecklist:
            return checklistBody(for: task)
        }
    }

    static func prompt(
        for tasks: [ActionTask], format: CopyFormat, contextNotes: [UUID: String] = [:]
    ) -> String {
        guard let first = tasks.first else { return "" }
        guard tasks.count > 1 else {
            return prompt(for: first, format: format, contextNote: contextNotes[first.id])
        }

        switch format {
        case .fullContext:
            let items = tasks.enumerated().map { index, task in
                "## \(index + 1). \(fullContextBody(for: task, contextNote: contextNotes[task.id]))"
            }
            return "Help me make progress on these \(tasks.count) action items:\n\n"
                + items.joined(separator: "\n\n---\n\n")
        case .concise:
            return tasks.enumerated()
                .map {
                    let body = conciseBody(for: $0.element)
                        .replacingOccurrences(of: "\n", with: "\n   ")
                    return "\($0.offset + 1). \(body)"
                }
                .joined(separator: "\n\n")
        case .markdownChecklist:
            return tasks.map { checklistBody(for: $0) }.joined(separator: "\n")
        }
    }

    /// Subject line with completion state, for the formats that don't carry a
    /// `[x]` checkbox — without it a bulk "make progress on these N items"
    /// prompt presents finished work as open.
    private static func subjectLine(for task: ActionTask) -> String {
        task.done ? "\(task.plainSubject) (completed)" : task.plainSubject
    }

    private static func fullContextBody(for task: ActionTask, contextNote: String?) -> String {
        var out = subjectLine(for: task)
        if !task.body.isEmpty {
            out += "\n\n\(task.body)"
        }
        if !task.details.isEmpty {
            out += "\n\nContext:\n" + detailLines(task.details).joined(separator: "\n")
        }
        if let note = contextNote?.trimmingCharacters(in: .whitespacesAndNewlines), !note.isEmpty {
            out += "\n\nContext note:\n\(note)"
        }
        if !task.comments.isEmpty {
            let block = task.comments
                .map { c in
                    let ts = c.timestamp.isEmpty ? "" : " (\(c.timestamp))"
                    return "- \(c.author)\(ts): \(c.text)"
                }
                .joined(separator: "\n")
            out += "\n\nPrior comments:\n\(block)"
        }
        if !task.deepLinks.isEmpty {
            let block = task.deepLinks
                .compactMap { link in link.openURL.map { "- \(link.displayLabel): \($0.absoluteString)" } }
                .joined(separator: "\n")
            out += "\n\nLinks:\n\(block)"
        }
        return out
    }

    private static func conciseBody(for task: ActionTask) -> String {
        let summary = task.summary
        guard !summary.isEmpty else { return subjectLine(for: task) }
        return "\(subjectLine(for: task))\n\(summary)"
    }

    /// A task's details as a markdown list: two spaces per depth level, and
    /// continuation lines (wrapped text, fenced code) indented under their
    /// bullet.
    static func detailLines(_ details: [TaskDetail], baseIndent: String = "") -> [String] {
        details.flatMap { detail -> [String] in
            let pad = baseIndent + String(repeating: "  ", count: detail.depth)
            let parts = detail.text.components(separatedBy: "\n")
            return ["\(pad)- \(parts[0])"] + parts.dropFirst().map { "\(pad)  \($0)" }
        }
    }

    private static func checklistBody(for task: ActionTask) -> String {
        var lines = ["- [\(task.done ? "x" : " ")] \(task.plainSubject)"]
        if !task.body.isEmpty {
            lines.append(contentsOf: task.body.split(separator: "\n").map { "  \($0)" })
        }
        lines.append(contentsOf: detailLines(task.details, baseIndent: "  "))
        // Non-URL refs (crossRef/plainRef) are omitted, matching the expanded
        // Links list and fullContext: a checklist link without a target would
        // render as a broken `[label]()`.
        lines.append(contentsOf: task.deepLinks.compactMap { link in
            link.openURL.map { "  - [\(link.displayLabel)](\($0.absoluteString))" }
        })
        return lines.joined(separator: "\n")
    }

    // MARK: - Command builders (pure, unit-tested)

    /// POSIX single-quote a string so it survives as one shell argument,
    /// regardless of spaces or metacharacters. Embedded single quotes are
    /// closed, backslash-escaped, and reopened (`'\''`).
    nonisolated static func shellQuote(_ s: String) -> String {
        "'" + s.replacingOccurrences(of: "'", with: "'\\''") + "'"
    }

    /// Expand a custom launch-command template. `{claude}` and `{cwd}` are
    /// replaced with shell-quoted values, so the user writes them unquoted:
    /// e.g. `kitty -d {cwd} -e {claude}`.
    /// `arguments` follow the claude path inside `{claude}`, each quoted.
    static func expandCustomCommand(
        template: String, claudePath: String, cwd: String, arguments: [String] = []
    ) -> String {
        let claude = ([claudePath] + arguments).map { shellQuote($0) }.joined(separator: " ")
        return template
            .replacingOccurrences(of: "{claude}", with: claude)
            .replacingOccurrences(of: "{cwd}", with: shellQuote(cwd))
    }

    /// Escape a string for embedding inside a double-quoted shell token:
    /// backslash first, then the double quote.
    static func shellDoubleQuoteEscape(_ s: String) -> String {
        s.replacingOccurrences(of: "\\", with: "\\\\")
         .replacingOccurrences(of: "\"", with: "\\\"")
    }

    /// Escape a string so it can be embedded inside an AppleScript string
    /// literal in NSAppleScript source. Only `\` and `"` need escaping; the
    /// sequences `\\` and `\"` are honoured by NSAppleScript/osascript on
    /// macOS, even though they aren't in the AppleScript Language Guide. To
    /// embed a literal newline/tab, use AppleScript string concatenation
    /// instead — those escapes are not defined for AppleScript strings.
    /// `nonisolated`: pure string work, also called by `TerminalHandoff`.
    nonisolated static func appleScriptEscape(_ s: String) -> String {
        s.replacingOccurrences(of: "\\", with: "\\\\")
         .replacingOccurrences(of: "\"", with: "\\\"")
    }

    /// The shell command run inside Terminal.app / iTerm2: cd to the working
    /// dir, print the clipboard-paste hint, then exec claude. The folder and
    /// the claude path are single-quoted (`shellQuote`), as in
    /// `makeGhosttyScript`: inside double quotes `$(…)`, backticks and `$VAR`
    /// still expand, so a folder named `proj$(…)` ran that command on Resume.
    nonisolated static func makeTerminalShellCommand(
        claudePath: String, cwd: String, purpose: CLIPurpose = .actionItem
    ) -> String {
        let banner = purpose == .actionItem
            ? "Scout: action-item context copied to your clipboard. Paste with Cmd+V."
            : "Scout: resuming a Claude Code session."
        return "cd \(shellQuote(cwd)) && clear && "
            + "echo \(shellQuote(banner)) && "
            + "exec \(shellQuote(claudePath))"
            + purpose.arguments.map { " " + shellQuote($0) }.joined()
    }

    /// Build the AppleScript that opens a new Terminal.app window running the
    /// claude session. The returned string is ready to pass to
    /// `NSAppleScript(source:)` — already fully escaped, do not re-escape.
    static func makeTerminalAppScript(
        claudePath: String, cwd: String, purpose: CLIPurpose = .actionItem
    ) -> String {
        let cmd = appleScriptEscape(makeTerminalShellCommand(claudePath: claudePath, cwd: cwd, purpose: purpose))
        return """
        tell application "Terminal"
          activate
          do script "\(cmd)"
        end tell
        """
    }

    /// Build the AppleScript that opens a new iTerm2 window running the claude
    /// session. The returned string is ready to pass to `NSAppleScript(source:)`
    /// — already fully escaped, do not re-escape.
    static func makeITermScript(
        claudePath: String, cwd: String, purpose: CLIPurpose = .actionItem
    ) -> String {
        let cmd = appleScriptEscape(makeTerminalShellCommand(claudePath: claudePath, cwd: cwd, purpose: purpose))
        return """
        tell application "iTerm"
          activate
          set newWindow to (create window with default profile)
          tell current session of newWindow
            write text "\(cmd)"
          end tell
        end tell
        """
    }

    // MARK: - Ghostty

    private static let ghosttyBundleID = "com.mitchellh.ghostty"

    /// Common Homebrew + system paths. Scout.app is launched by macOS with
    /// a minimal PATH, so we probe absolute locations instead of relying on
    /// `which`.
    private nonisolated static let tmuxPaths = [
        "/opt/homebrew/bin/tmux",
        "/usr/local/bin/tmux",
        "/usr/bin/tmux",
    ]

    private static func launchCLI(cwd: URL, config: CLIConfig, purpose: CLIPurpose) async throws {
        // A login-shell spawn can take as long as a full shell startup.
        let override = config.claudePathOverride
        let resolved = await Task.detached(priority: .userInitiated) {
            resolveClaudePath(override: override)
        }.value
        guard let claudePath = resolved else {
            throw LaunchError.claudeCLINotFound
        }
        switch config.terminal {
        case .auto:        try await launchAuto(claudePath: claudePath, cwd: cwd, purpose: purpose)
        case .terminalApp: try launchTerminalApp(claudePath: claudePath, cwd: cwd, purpose: purpose)
        case .iterm2:      try launchITerm(claudePath: claudePath, cwd: cwd, purpose: purpose)
        case .custom:
            try launchCustom(claudePath: claudePath, cwd: cwd, command: config.customCommand, purpose: purpose)
        }
    }

    /// Auto: Ghostty+tmux → fresh Ghostty window → Terminal.app fallback, so
    /// it works whether or not the user runs Ghostty.
    private static func launchAuto(claudePath: String, cwd: URL, purpose: CLIPurpose) async throws {
        if let ghosttyURL = NSWorkspace.shared.urlForApplication(
            withBundleIdentifier: ghosttyBundleID
        ) {
            // tmux is two child processes waited on to exit: off the main thread.
            let viaTmux = await Task.detached(priority: .userInitiated) {
                launchViaTmux(claudePath: claudePath, cwd: cwd, purpose: purpose)
            }.value
            if viaTmux {
                try await activateGhostty(ghosttyURL: ghosttyURL)
                return
            }
            try await launchFreshGhosttyWindow(ghosttyURL: ghosttyURL, claudePath: claudePath, cwd: cwd, purpose: purpose)
            return
        }
        try launchTerminalApp(claudePath: claudePath, cwd: cwd, purpose: purpose)
    }

    /// Common install locations for the `claude` CLI. Probed in order so
    /// Anthropic's `~/.local/bin` installer default wins over a Homebrew
    /// path that might be stale.
    private nonisolated static let claudePaths: [String] = [
        (NSString(string: "~/.local/bin/claude") as NSString).expandingTildeInPath,
        "/opt/homebrew/bin/claude",
        "/usr/local/bin/claude",
    ]

    /// Resolve `claude` to an absolute path, or nil if it can't be found.
    ///
    /// - If `override` is non-empty, it is authoritative: returned only if it
    ///   is an executable file, otherwise nil (so a typo'd override surfaces a
    ///   "not found" error instead of being masked by the probe fallback). A
    ///   leading `~` expands against `home`, so an override saved as
    ///   `~/.local/bin/claude` still resolves (#715 review).
    /// - If `override` is empty, probe well-known locations, then ask the
    ///   user's login shell (picks up mise/asdf/nvm-style installs).
    ///
    /// `nonisolated`: touches only `FileManager`/`ProcessInfo`/`Process`/
    /// `Pipe`, never main-actor state, so it's safe to call off the main
    /// thread — PrerequisiteChecker's default resolver does exactly that via
    /// `Task.detached`, since the login-shell spawn below can block for the
    /// length of a full shell startup and must never do that on the main
    /// thread (e.g. a prerequisites screen polling every few seconds).
    nonisolated static func resolveClaudePath(override: String,
                                              home: URL = FileManager.default.homeDirectoryForCurrentUser) -> String? {
        let trimmed = override.trimmingCharacters(in: .whitespacesAndNewlines)
        if !trimmed.isEmpty {
            let path: String
            if trimmed == "~" {
                path = home.path
            } else if trimmed.hasPrefix("~/") {
                path = home.appendingPathComponent(String(trimmed.dropFirst(2))).path
            } else {
                path = trimmed
            }
            return FileManager.default.isExecutableFile(atPath: path) ? path : nil
        }
        if let direct = claudePaths.first(where: {
            FileManager.default.isExecutableFile(atPath: $0)
        }) {
            return direct
        }
        let shellPath = ProcessInfo.processInfo.environment["SHELL"] ?? "/bin/zsh"
        let task = Process()
        task.executableURL = URL(fileURLWithPath: shellPath)
        // -l + -c sources the login init files (.zprofile / .bash_profile)
        // so PATH from the user's shell setup is available for `command -v`.
        task.arguments = ["-lc", "command -v claude"]
        let pipe = Pipe()
        task.standardOutput = pipe
        task.standardError = Pipe()
        do {
            try task.run()
            task.waitUntilExit()
        } catch {
            return nil
        }
        guard task.terminationStatus == 0 else { return nil }
        let data = pipe.fileHandleForReading.readDataToEndOfFile()
        let resolved = (String(data: data, encoding: .utf8) ?? "")
            .trimmingCharacters(in: .whitespacesAndNewlines)
        return resolved.isEmpty ? nil : resolved
    }

    /// Returns true if a tmux session was found and a `claude` window was
    /// successfully spawned in it.
    private nonisolated static func launchViaTmux(claudePath: String, cwd: URL, purpose: CLIPurpose) -> Bool {
        guard let tmuxPath = tmuxPaths.first(where: {
            FileManager.default.isExecutableFile(atPath: $0)
        }) else { return false }

        guard let session = firstTmuxSession(tmuxPath: tmuxPath) else {
            return false
        }

        let task = Process()
        task.executableURL = URL(fileURLWithPath: tmuxPath)
        // Point tmux at the user's default socket dir explicitly. GUI apps
        // inherit `TMPDIR=/var/folders/…`, while tmux stores its socket at
        // `/tmp/tmux-$UID/default` under the shell convention.
        task.environment = tmuxEnvironment()
        task.arguments = makeTmuxNewWindowArguments(
            session: session, claudePath: claudePath, cwd: cwd.path, purpose: purpose)
        task.standardOutput = Pipe()
        task.standardError = Pipe()
        do {
            try task.run()
            task.waitUntilExit()
        } catch {
            return false
        }
        return task.terminationStatus == 0
    }

    /// argv for `tmux new-window`: claude and its arguments as separate argv
    /// entries, so no shell quoting is involved.
    nonisolated static func makeTmuxNewWindowArguments(
        session: String, claudePath: String, cwd: String, purpose: CLIPurpose = .actionItem
    ) -> [String] {
        ["new-window", "-t", "\(session):", "-c", cwd, "-n", "claude", claudePath] + purpose.arguments
    }

    /// Lists tmux sessions and returns the first attached one (or the first
    /// session overall if none are attached).
    private nonisolated static func firstTmuxSession(tmuxPath: String) -> String? {
        let task = Process()
        task.executableURL = URL(fileURLWithPath: tmuxPath)
        task.environment = tmuxEnvironment()
        // "0 name" for attached, "1 name" for detached — sort puts
        // attached sessions first.
        task.arguments = [
            "list-sessions",
            "-F", "#{?session_attached,0,1} #{session_name}",
        ]
        let pipe = Pipe()
        task.standardOutput = pipe
        task.standardError = Pipe()
        do {
            try task.run()
            task.waitUntilExit()
        } catch {
            return nil
        }
        if task.terminationStatus != 0 { return nil }
        let data = pipe.fileHandleForReading.readDataToEndOfFile()
        let output = String(data: data, encoding: .utf8) ?? ""
        let sorted = output
            .split(whereSeparator: \.isNewline)
            .map(String.init)
            .sorted()
        guard let first = sorted.first else { return nil }
        let parts = first.split(separator: " ", maxSplits: 1)
        guard parts.count == 2 else { return nil }
        return String(parts[1])
    }

    private nonisolated static func tmuxEnvironment() -> [String: String] {
        var env = ProcessInfo.processInfo.environment
        env["TMPDIR"] = "/tmp"
        return env
    }

    /// Claude is already running in its tmux window by now, so the message
    /// says so: only bringing Ghostty forward failed.
    private static func activateGhostty(ghosttyURL: URL) async throws {
        let config = NSWorkspace.OpenConfiguration()
        config.activates = true
        config.createsNewApplicationInstance = false
        do {
            _ = try await NSWorkspace.shared.openApplication(at: ghosttyURL, configuration: config)
        } catch {
            throw LaunchError.ghosttyLaunchFailed(
                "Claude started in a new tmux window, but Ghostty couldn't be brought to the front (\(error.localizedDescription)).")
        }
    }

    private static func launchFreshGhosttyWindow(
        ghosttyURL: URL,
        claudePath: String,
        cwd: URL,
        purpose: CLIPurpose
    ) async throws {
        let scriptURL = URL(fileURLWithPath: NSTemporaryDirectory())
            .appendingPathComponent("scout-launch-claude-\(UUID().uuidString).sh")
        do {
            try makeGhosttyScript(claudePath: claudePath, cwd: cwd, purpose: purpose)
                .write(to: scriptURL, atomically: true, encoding: .utf8)
            try FileManager.default.setAttributes(
                [.posixPermissions: NSNumber(value: 0o755)],
                ofItemAtPath: scriptURL.path
            )
        } catch {
            throw LaunchError.scriptWriteFailed(error.localizedDescription)
        }

        // `--command=` is a Ghostty CLI config override — it wins over the
        // user's `command = …` line in ~/.config/ghostty/config for this
        // instance. `createsNewApplicationInstance = true` is required on
        // macOS so our args aren't silently dropped by app activation.
        let config = NSWorkspace.OpenConfiguration()
        config.activates = true
        config.createsNewApplicationInstance = true
        config.arguments = ["--command=\(scriptURL.path)"]

        do {
            _ = try await NSWorkspace.shared.openApplication(at: ghosttyURL, configuration: config)
        } catch {
            try? FileManager.default.removeItem(at: scriptURL)
            throw LaunchError.ghosttyLaunchFailed(error.localizedDescription)
        }
    }

    /// Single-quoted folder and claude path, for the reason on
    /// `makeTerminalShellCommand`.
    nonisolated static func makeGhosttyScript(claudePath: String, cwd: URL, purpose: CLIPurpose = .actionItem) -> String {
        let banner = purpose == .actionItem
            ? """
              echo "Scout: action-item context copied to your clipboard."
              echo "When Claude prompts you, paste (Cmd+V) and press Enter to send."
              """
            : "echo \"Scout: resuming a Claude Code session.\""
        let arguments = purpose.arguments.map { " " + shellQuote($0) }.joined()
        // Ghostty inherits Scout's minimal launchd PATH, so we exec `claude`
        // by absolute path rather than relying on PATH lookup.
        return """
        #!/bin/bash
        cd \(shellQuote(cwd.path)) || exit 1
        clear
        \(banner)
        echo
        exec \(shellQuote(claudePath))\(arguments)
        """
    }

    // MARK: - Terminal.app / iTerm2 / Custom

    private static let itermBundleID = "com.googlecode.iterm2"

    private static func launchTerminalApp(claudePath: String, cwd: URL, purpose: CLIPurpose) throws {
        try runAppleScript(makeTerminalAppScript(claudePath: claudePath, cwd: cwd.path, purpose: purpose))
    }

    private static func launchITerm(claudePath: String, cwd: URL, purpose: CLIPurpose) throws {
        guard NSWorkspace.shared.urlForApplication(
            withBundleIdentifier: itermBundleID
        ) != nil else {
            throw LaunchError.iterm2NotInstalled
        }
        try runAppleScript(makeITermScript(claudePath: claudePath, cwd: cwd.path, purpose: purpose))
    }

    private static func launchCustom(claudePath: String, cwd: URL, command: String, purpose: CLIPurpose) throws {
        let trimmed = command.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { throw LaunchError.customCommandEmpty }
        let expanded = expandCustomCommand(
            template: trimmed, claudePath: claudePath, cwd: cwd.path, arguments: purpose.arguments)
        let shell = ProcessInfo.processInfo.environment["SHELL"] ?? "/bin/zsh"
        let task = Process()
        task.executableURL = URL(fileURLWithPath: shell)
        // Login shell so PATH-dependent commands (the user's terminal binary)
        // resolve. Launch-and-forget: the command spawns a GUI terminal and we
        // don't block the UI waiting on it.
        task.arguments = ["-lc", expanded]
        task.standardOutput = Pipe()
        task.standardError = Pipe()
        do {
            try task.run()
        } catch {
            throw LaunchError.terminalLaunchFailed(error.localizedDescription)
        }
    }

    /// Run an AppleScript source string. Surfaces compile and execution
    /// errors: a permission refusal as `automationDenied` or
    /// `accessibilityDenied` (so the alert can open the right System Settings
    /// pane), anything else as `terminalLaunchFailed`.
    /// Internal (not private) so `TerminalHandoff.run` and `GhosttyLauncher`
    /// reuse it; `nonisolated` because `GhosttyLauncher` runs its script, with
    /// its `delay`s, off the main thread.
    nonisolated static func runAppleScript(_ source: String) throws {
        guard let script = NSAppleScript(source: source) else {
            throw LaunchError.terminalLaunchFailed("Could not compile the launch AppleScript.")
        }
        var errorInfo: NSDictionary?
        script.executeAndReturnError(&errorInfo)
        if let errorInfo {
            throw appleScriptError(
                number: errorInfo[NSAppleScript.errorNumber] as? Int,
                message: errorInfo[NSAppleScript.errorMessage] as? String)
        }
    }

    /// AppleScript's error numbers for "not allowed": -1743 is a missing
    /// Automation grant; -1719 and -25211 are System Events refusing
    /// keystrokes without Accessibility.
    nonisolated static func appleScriptError(number: Int?, message: String?) -> LaunchError {
        let msg = message ?? "unknown AppleScript error"
        switch number {
        case -1743:          return .automationDenied(msg)
        case -1719, -25211:  return .accessibilityDenied
        default:             return .terminalLaunchFailed(msg)
        }
    }

    // MARK: - Claude Desktop

    static let claudeDesktopBundleID = "com.anthropic.claudefordesktop"

    private static func launchClaudeDesktop(prompt: String, mode: DesktopMode) throws {
        guard NSWorkspace.shared.urlForApplication(
            withBundleIdentifier: claudeDesktopBundleID
        ) != nil else {
            throw LaunchError.claudeDesktopNotInstalled
        }
        guard let url = makeDesktopURL(prompt: prompt, mode: mode) else {
            throw LaunchError.urlBuildFailed
        }
        NSWorkspace.shared.open(url)
    }

    /// Build the claude:// deep link for a desktop mode. Pure and unit-tested;
    /// URLComponents handles percent-encoding of the prompt and folder path.
    /// Routes documented at support.claude.com article 14729294.
    static func makeDesktopURL(prompt: String, mode: DesktopMode) -> URL? {
        var components = URLComponents()
        components.scheme = "claude"
        components.path = "/new"
        components.queryItems = [URLQueryItem(name: "q", value: prompt)]
        switch mode {
        case .chat:
            components.host = "claude.ai"
        case .cowork(let folder):
            components.host = "cowork"
            components.queryItems?.append(
                URLQueryItem(name: "folder", value: folder.path))
        case .code(let folder):
            components.host = "code"
            components.queryItems?.append(
                URLQueryItem(name: "folder", value: folder.path))
        }
        return components.url
    }
}
