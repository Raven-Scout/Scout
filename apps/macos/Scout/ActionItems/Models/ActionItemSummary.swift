import Foundation

/// Lift only a trailing arrow note into Linked notes, leaving inline source links in the lede.
nonisolated struct ActionItemSummary: Equatable, Sendable {
    let lede: String
    let trailingNote: String?

    private static let trailing = try! NSRegularExpression(pattern: #"\s*(?:·\s*)?(?:->|→)\s*\[\[([^\]\n]+)\]\]\s*$"#)

    static func parse(_ body: String) -> ActionItemSummary {
        guard let match = trailing.firstMatch(in: body, range: NSRange(body.startIndex..., in: body)),
              let range = Range(match.range, in: body), let target = Range(match.range(at: 1), in: body) else {
            return ActionItemSummary(lede: body, trailingNote: nil)
        }
        return ActionItemSummary(lede: String(body[..<range.lowerBound]).trimmingCharacters(in: .whitespacesAndNewlines),
                                 trailingNote: String(body[target]))
    }
}
