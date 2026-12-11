import Foundation

/// Explicit spaces read from context notes. Blocking file work belongs off the main actor.
nonisolated enum ActionItemSpaces {
    static func resolve(noteSpace: String?, kind: ActionSection.Kind) -> String? {
        guard let noteSpace else { return nil }
        return NoteFrontmatter.spaceKey(noteSpace)
    }

    static func load(_ sections: [ActionSection], scoutDirectory: URL) -> [String: String] {
        var spaces: [String: String] = [:]
        var seen: Set<String> = []
        for section in sections {
            for task in section.tasks + section.collapsed.flatMap(\.tasks) {
                guard let tag = task.shortPrefix, seen.insert(tag).inserted,
                      let url = TaskContextNote.url(for: tag, scoutDirectory: scoutDirectory),
                      let text = frontmatter(at: url),
                      let space = resolve(noteSpace: NoteFrontmatter(text: text).space, kind: section.kind)
                else { continue }
                spaces[tag] = space
            }
        }
        return spaces
    }

    /// Stop at the closing fence or 4 KB, including for large or malformed notes.
    private static func frontmatter(at url: URL) -> String? {
        guard let handle = try? FileHandle(forReadingFrom: url) else { return nil }
        defer { try? handle.close() }
        var bytes = Data()
        var line = Data()
        var opened = false
        for _ in 0..<4096 {
            guard let byte = try? handle.read(upToCount: 1) else { return nil }
            if byte.isEmpty {
                guard opened, String(data: line, encoding: .utf8)?
                    .trimmingCharacters(in: .whitespacesAndNewlines) == "---" else { return nil }
                return String(data: bytes, encoding: .utf8)
            }
            bytes.append(byte)
            line.append(byte)
            if byte.first == 10 {
                guard let text = String(data: line, encoding: .utf8) else { return nil }
                let fence = text.trimmingCharacters(in: .whitespacesAndNewlines) == "---"
                if !opened {
                    guard fence else { return nil }
                    opened = true
                } else if fence {
                    return String(data: bytes, encoding: .utf8)
                }
                line.removeAll(keepingCapacity: true)
            }
        }
        return nil
    }

    static func ordered(_ spaces: Set<String>) -> [String] {
        spaces.sorted {
            if $0 == $1 { return false }
            if $0 == VaultLayout.defaultSpace { return true }
            if $1 == VaultLayout.defaultSpace { return false }
            return $0 < $1
        }
    }
}
