import Foundation

/// A change's exact edit, read from the diff the engine prints: which files it changed, how many lines it added
/// and removed, and each line marked as added, removed, unchanged or header. Pure. The detail says the counts in
/// a sentence and keeps the raw lines behind "Technical details".
nonisolated struct EditSummary: Equatable, Sendable {
    nonisolated struct File: Equatable, Sendable {
        var path: String
        var added = 0
        var removed = 0
    }

    nonisolated enum LineKind: Equatable, Sendable {
        case added, removed, context
        /// A file header, a position marker, or any other line that is not part of the text itself.
        case header
    }

    nonisolated struct Line: Equatable, Sendable {
        let kind: LineKind
        let text: String
    }

    /// How many lines show before "Show all".
    static let foldedLineCount = 200
    /// How the engine marks a diff it cut for length (its last line).
    static let cutNotePrefix = "\u{2026} (diff cut"
    static let cutNote = "This edit is too long to show in full. These are its first lines."

    let files: [File]
    let lines: [Line]
    /// The engine cut the diff for length: the lines and counts cover only the first part.
    let cut: Bool

    var added: Int { files.reduce(0) { $0 + $1.added } }
    var removed: Int { files.reduce(0) { $0 + $1.removed } }

    /// The lines on screen: the first `foldedLineCount` until the owner asks for all of them.
    func visibleLines(showAll: Bool) -> [Line] {
        showAll || lines.count <= Self.foldedLineCount ? lines : Array(lines.prefix(Self.foldedLineCount))
    }

    /// How many lines sit behind "Show all".
    var foldedAwayCount: Int { max(0, lines.count - Self.foldedLineCount) }

    static func showAllLabel(_ total: Int) -> String { "Show all \(total) lines" }

    static func parse(_ diff: String) -> EditSummary {
        var raw = diff.split(omittingEmptySubsequences: false, whereSeparator: \.isNewline).map(String.init)
        while let last = raw.last, last.trimmingCharacters(in: .whitespaces).isEmpty { raw.removeLast() }
        var cut = false
        if let last = raw.last, last.hasPrefix(cutNotePrefix) {
            cut = true
            raw.removeLast()
        }

        var files: [File] = []
        var lines: [Line] = []
        /// Past the current file's header, where `+` and `-` start edited lines.
        var inBody = false
        /// The current file began with a `diff --git` line, so a later `---` inside its body is a removed line.
        var announced = false

        for (index, line) in raw.enumerated() {
            if line.hasPrefix("diff --git ") {
                files.append(File(path: pathAfterMarker(" b/", in: line) ?? ""))
                inBody = false
                announced = true
                lines.append(Line(kind: .header, text: line))
                continue
            }
            let nextIsNewSide = index + 1 < raw.count && raw[index + 1].hasPrefix("+++ ")
            if line.hasPrefix("--- "), nextIsNewSide, !announced || !inBody {
                // A file's old side. Without a `diff --git` line before it, it is also where the file starts.
                if !announced {
                    files.append(File(path: side(line) ?? ""))
                }
                inBody = false
                lines.append(Line(kind: .header, text: line))
                continue
            }
            if !inBody {
                if line.hasPrefix("+++ ") {
                    if let path = side(line), !files.isEmpty { files[files.count - 1].path = path }
                    inBody = true
                } else if line.hasPrefix("rename to ") {
                    if !files.isEmpty { files[files.count - 1].path = unquoted(String(line.dropFirst("rename to ".count))) }
                } else if line.hasPrefix("@@") {
                    inBody = true
                }
                lines.append(Line(kind: .header, text: line))
                continue
            }
            if files.isEmpty { files.append(File(path: "")) }
            if line.hasPrefix("@@") || line.hasPrefix("\\") {
                lines.append(Line(kind: .header, text: line))
            } else if line.hasPrefix("+") {
                files[files.count - 1].added += 1
                lines.append(Line(kind: .added, text: line))
            } else if line.hasPrefix("-") {
                files[files.count - 1].removed += 1
                lines.append(Line(kind: .removed, text: line))
            } else {
                lines.append(Line(kind: .context, text: line))
            }
        }
        return EditSummary(files: files, lines: lines, cut: cut)
    }

    /// "12 lines added, 3 removed."
    static func lineCounts(added: Int, removed: Int) -> String {
        func lines(_ n: Int) -> String { "\(n) \(n == 1 ? "line" : "lines")" }
        switch (added > 0, removed > 0) {
        case (true, true): return "\(lines(added)) added, \(removed) removed."
        case (true, false): return "\(lines(added)) added."
        case (false, true): return "\(lines(removed)) removed."
        case (false, false): return "No lines were added or removed."
        }
    }

    // MARK: - Paths

    /// The path on a `--- a/x` or `+++ b/x` line; nil for `/dev/null` (the file was added or deleted).
    private static func side(_ line: String) -> String? {
        var path = unquoted(String(line.dropFirst(4)))
        guard path != "/dev/null" else { return nil }
        if path.hasPrefix("a/") || path.hasPrefix("b/") { path.removeFirst(2) }
        return path
    }

    private static func pathAfterMarker(_ marker: String, in line: String) -> String? {
        guard let range = line.range(of: marker, options: .backwards) else { return nil }
        return unquoted(String(line[range.upperBound...]))
    }

    /// Git quotes a path with unusual characters and may follow it with a tab.
    private static func unquoted(_ path: String) -> String {
        path.trimmingCharacters(in: .whitespaces).trimmingCharacters(in: CharacterSet(charactersIn: "\""))
    }
}
