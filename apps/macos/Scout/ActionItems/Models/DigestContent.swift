import Foundation

/// The Scout Digest section split by its contract headings. Tables (Your Input Needed) are not part of it.
nonisolated struct DigestContent: Equatable, Sendable {
    struct FileLine: Equatable, Sendable, Identifiable {
        let id: Int
        let note: String?
        let name: String
        let reason: String
    }

    /// The paragraph before the first `### `, Markdown emphasis kept.
    let summary: String?
    /// Bullets under "Files to Review".
    let files: [FileLine]
    /// Bullets under a heading that starts with "KB Growth".
    let growth: [String]
    /// Every bullet under no heading or another heading.
    let other: [String]

    init(section: ActionSection) {
        var files: [FileLine] = []
        var growth: [String] = []
        var other: [String] = []
        for group in section.bulletGroups {
            let heading = group.subhead?.trimmingCharacters(in: .whitespaces).lowercased()
            if heading == "files to review" {
                for bullet in group.bullets { files.append(Self.fileLine(bullet, id: files.count)) }
            } else if let heading, heading.hasPrefix("kb growth") {
                growth += group.bullets
            } else {
                other += group.bullets
            }
        }
        self.summary = section.lead
        self.files = files
        self.growth = growth
        self.other = other
    }

    private static let separators = [" — ", " – ", " - "]

    private static func fileLine(_ raw: String, id: Int) -> FileLine {
        var text = raw.trimmingCharacters(in: .whitespaces)
        // A bold wrapper around the whole line is emphasis, not content.
        if text.hasPrefix("**"), text.hasSuffix("**"), text.count > 4,
           !text.dropFirst(2).dropLast(2).contains("**") {
            text = String(text.dropFirst(2).dropLast(2))
        }
        func firstSeparator(in s: String) -> Range<String.Index>? {
            separators.compactMap { s.range(of: $0) }.min { $0.lowerBound < $1.lowerBound }
        }
        func clean(_ s: String) -> String {
            var t = s.trimmingCharacters(in: .whitespaces)
            if t.hasPrefix("**"), t.hasSuffix("**"), t.count > 4, !t.dropFirst(2).dropLast(2).contains("**") {
                t = String(t.dropFirst(2).dropLast(2))
            }
            while t.hasPrefix("**") && !t.dropFirst(2).contains("**") { t = String(t.dropFirst(2)) }
            while t.hasSuffix("**") && !t.dropLast(2).contains("**") { t = String(t.dropLast(2)) }
            return t.trimmingCharacters(in: .whitespaces)
        }
        if let link = FirstWikilink.first(in: text) {
            let linkName = link.alias.flatMap { $0.isEmpty ? nil : $0 }
                ?? link.target.split(separator: "/").last.map(String.init) ?? link.target
            let before = String(text[..<link.range.lowerBound])
            let after = String(text[link.range.upperBound...])
            let prefix = clean(before)
            let name = prefix.isEmpty ? linkName : prefix + " " + linkName
            // The separator is only looked for after the link, past any closing `**`: a spaced dash, or a
            // colon right there (`**[[path|NAME]]**: reason`). A colon further on belongs to the reason.
            let tail = String(after.drop { $0 == "*" })
            let reasonSource = separators.first { tail.hasPrefix($0) }.map { String(tail.dropFirst($0.count)) }
                ?? (tail.hasPrefix(":") ? String(tail.dropFirst()) : tail)
            return FileLine(id: id, note: link.target, name: name, reason: clean(reasonSource))
        }
        if let range = firstSeparator(in: text) {
            return FileLine(id: id, note: nil, name: clean(String(text[..<range.lowerBound])),
                            reason: clean(String(text[range.upperBound...])))
        }
        return FileLine(id: id, note: nil, name: clean(text), reason: "")
    }
}
