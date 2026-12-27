import Foundation

/// Explicit spaces read from context notes. Blocking file work belongs off the main actor.
nonisolated enum ActionItemSpaces {
    static func resolve(noteSpace: String?) -> String? {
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
                      let space = resolve(noteSpace: NoteFrontmatter(text: text).space)
                else { continue }
                spaces[tag] = space
            }
        }
        return spaces
    }

    /// Open without blocking and check the same descriptor we read, as RunProgress does.
    /// Drop a partial last line so a split UTF-8 character in the body
    /// cannot hide the space and a truncated line cannot become a closing fence.
    private static func frontmatter(at url: URL) -> String? {
        let fd = open(url.path, O_RDONLY | O_NOFOLLOW | O_NONBLOCK)
        guard fd >= 0 else { return nil }
        defer { close(fd) }
        var info = stat()
        guard fstat(fd, &info) == 0, (info.st_mode & S_IFMT) == S_IFREG else { return nil }
        let limit = 4096
        var buffer = [UInt8](repeating: 0, count: limit)
        let count = read(fd, &buffer, limit)
        guard count > 0 else { return nil }
        let bytes = buffer[0..<count]
        if info.st_size > count {
            guard let end = bytes.lastIndex(of: 10) else { return nil }
            return String(bytes: bytes[..<end], encoding: .utf8)
        }
        return String(bytes: bytes, encoding: .utf8)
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
