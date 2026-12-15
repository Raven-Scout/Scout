import Foundation

/// An action item's context note, `<vault>/action-items/context/<TAG>.md`.
/// The daily file keeps one line per action item; this note holds its status,
/// evidence and links, and goes into Full context / Launch Claude. Read when
/// something asks for it (the action item's page, Copy, an agent session),
/// never during the parse or a row's paint.
nonisolated enum TaskContextNote {
    /// The `[#TAG]` recognition grammar: 2–8 of `[A-Z0-9]`, at least one
    /// letter. Checked here too, independent of the parser, so no other
    /// string can become a path.
    static func isValidTag(_ tag: String) -> Bool {
        guard (2...8).contains(tag.unicodeScalars.count) else { return false }
        var hasLetter = false
        for scalar in tag.unicodeScalars {
            switch scalar {
            case "A"..."Z": hasLetter = true
            case "0"..."9": continue
            default: return false
            }
        }
        return hasLetter
    }

    static func url(for tag: String, scoutDirectory: URL) -> URL? {
        guard isValidTag(tag) else { return nil }
        return scoutDirectory
            .appendingPathComponent(VaultLayout.contextNotesDir, isDirectory: true)
            .appendingPathComponent("\(tag).md", isDirectory: false)
    }

    /// Read at launch time off the main actor. An empty note is still a valid reference.
    static func launchContext(tag: String?, scoutDirectory: URL,
                              usesReferences: Bool) async -> (body: String?, exists: Bool) {
        guard let tag, let url = url(for: tag, scoutDirectory: scoutDirectory) else { return (nil, false) }
        return await Task.detached(priority: .userInitiated) { () -> (String?, Bool) in
            if usesReferences { return (nil, FileManager.default.fileExists(atPath: url.path)) }
            let body = load(tag: tag, scoutDirectory: scoutDirectory)
            return (body, body != nil)
        }.value
    }

    /// A context note read once: where it lives, its body without frontmatter, and its dates.
    struct Note: Equatable, Sendable {
        let path: String
        let body: String
        let frontmatter: NoteFrontmatter
    }

    /// The note body without frontmatter, trimmed; nil when there's no tag,
    /// no file, it isn't UTF-8, or nothing is left after the frontmatter.
    static func load(tag: String?, scoutDirectory: URL) -> String? {
        read(tag: tag, scoutDirectory: scoutDirectory)?.body
    }

    /// `path` is vault-relative ("action-items/context/XI7391.md"). Nil as `load` is nil.
    static func read(tag: String?, scoutDirectory: URL, timeZone: TimeZone = .current) -> Note? {
        guard let tag, let url = url(for: tag, scoutDirectory: scoutDirectory),
              let data = try? Data(contentsOf: url),
              let text = String(data: data, encoding: .utf8) else { return nil }
        let body = stripFrontmatter(text).trimmingCharacters(in: .whitespacesAndNewlines)
        guard !body.isEmpty else { return nil }
        return Note(path: "\(VaultLayout.contextNotesDir)/\(tag).md", body: body,
                    frontmatter: NoteFrontmatter(text: text, timeZone: timeZone))
    }

    /// A leading `---` fence, the lines up to the next `---`, and what follows. A fence line may end in `\r`.
    /// With no opening fence or no closing one, there is no frontmatter and the whole text is the body.
    static func splitFrontmatter(_ text: String) -> (frontmatter: [String], body: String) {
        let lines = text.components(separatedBy: "\n")
        func isFence(_ line: String) -> Bool { line.trimmingCharacters(in: .whitespacesAndNewlines) == "---" }
        guard let first = lines.first, isFence(first),
              let end = lines.indices.dropFirst().first(where: { isFence(lines[$0]) })
        else { return ([], text) }
        return (Array(lines[1..<end]), lines[(end + 1)...].joined(separator: "\n"))
    }

    static func stripFrontmatter(_ text: String) -> String {
        splitFrontmatter(text).body
    }
}
