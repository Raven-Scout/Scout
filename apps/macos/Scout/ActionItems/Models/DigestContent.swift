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

    private static func fileLine(_ text: String, id: Int) -> FileLine {
        if let link = FirstWikilink.first(in: text) {
            let name = link.alias.flatMap { $0.isEmpty ? nil : $0 }
                ?? link.target.split(separator: "/").last.map(String.init) ?? link.target
            var rest = String(text[link.range.upperBound...])
            rest = rest.drop { $0 == "*" || $0 == " " }.description
            for sep in separators where rest.hasPrefix(sep.trimmingCharacters(in: .whitespaces)) {
                rest = String(rest.dropFirst(sep.trimmingCharacters(in: .whitespaces).count))
                break
            }
            return FileLine(id: id, note: link.target, name: name, reason: rest.trimmingCharacters(in: .whitespaces))
        }
        var name = text
        var reason = ""
        let hit = separators.compactMap { sep in text.range(of: sep).map { ($0, sep) } }
            .min { $0.0.lowerBound < $1.0.lowerBound }
        if let (range, _) = hit {
            name = String(text[..<range.lowerBound])
            reason = String(text[range.upperBound...])
        }
        name = name.trimmingCharacters(in: .whitespaces)
        if name.hasPrefix("**"), name.hasSuffix("**"), name.count >= 4 { name = String(name.dropFirst(2).dropLast(2)) }
        return FileLine(id: id, note: nil, name: name, reason: reason.trimmingCharacters(in: .whitespaces))
    }
}
