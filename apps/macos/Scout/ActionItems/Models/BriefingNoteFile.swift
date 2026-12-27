import Foundation

/// Reads only regular Markdown files contained in the vault, independently of the knowledge-base index.
nonisolated enum BriefingNoteFile {
    struct File: Equatable, Sendable {
        let path: String
        let text: String
        let modified: Date
    }

    enum Outcome: Equatable, Sendable {
        case found(File), missing, refused, unreadable
    }

    /// The lexical check also runs before index resolution, so an unsafe target cannot gain an indexed alias.
    static func markdownPath(_ target: String) -> String? {
        var path = Substring(target)
        if let bar = path.firstIndex(of: "|") { path = path[..<bar] }
        if let hash = path.firstIndex(of: "#") { path = path[..<hash] }
        var name = path.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !name.isEmpty, !name.hasPrefix("/"), !name.contains("\0"),
              !name.split(separator: "/").contains("..") else { return nil }
        let ext = (name as NSString).pathExtension
        if ext.isEmpty { name += ".md" }
        else if ext.lowercased() != "md" { return nil }
        return name
    }

    static func read(target: String, scoutDirectory: URL) -> Outcome {
        readWithPath(target: target, scoutDirectory: scoutDirectory).outcome
    }

    /// Keeps a contained path for missing-note fallbacks and safe existing files that cannot be read.
    /// Refused paths never expose an external open action.
    static func readWithPath(target: String, scoutDirectory: URL) -> (path: String?, outcome: Outcome) {
        guard let path = markdownPath(target) else { return (nil, .refused) }
        let root = scoutDirectory.standardizedFileURL.resolvingSymlinksInPath()
        let candidate = root.appendingPathComponent(path).standardizedFileURL.resolvingSymlinksInPath()
        let rootParts = root.pathComponents
        let parts = candidate.pathComponents
        guard parts.count > rootParts.count, Array(parts.prefix(rootParts.count)) == rootParts,
              candidate.pathExtension.lowercased() == "md" else { return (nil, .refused) }
        let relative = parts.dropFirst(rootParts.count).joined(separator: "/")
        do {
            let attributes = try FileManager.default.attributesOfItem(atPath: candidate.path)
            guard attributes[.type] as? FileAttributeType == .typeRegular else { return (nil, .refused) }
            guard let modified = attributes[.modificationDate] as? Date else { return (relative, .unreadable) }
            do {
                let data = try Data(contentsOf: candidate)
                guard let text = String(data: data, encoding: .utf8) else { return (relative, .unreadable) }
                return (relative, .found(File(path: relative, text: text, modified: modified)))
            } catch {
                let error = error as NSError
                if error.domain == NSCocoaErrorDomain,
                   error.code == NSFileNoSuchFileError || error.code == NSFileReadNoSuchFileError {
                    return (relative, .missing)
                }
                return (relative, .unreadable)
            }
        } catch {
            let error = error as NSError
            if error.domain == NSCocoaErrorDomain,
               error.code == NSFileNoSuchFileError || error.code == NSFileReadNoSuchFileError {
                return (relative, .missing)
            }
            return (nil, .unreadable)
        }
    }
}
