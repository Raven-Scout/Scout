import Foundation

/// The run that last wrote a daily action-items file, from its newest live Run notes entry.
nonisolated struct RunStamp: Equatable, Sendable {
    let day: String
    /// The vault's clock as written, without time zone conversion.
    let time: String
    let slotKey: String

    var runName: String { slotKey.replacingOccurrences(of: "-", with: " ") }

    private static let pattern = try! NSRegularExpression(
        pattern: #"^\*\*(\d{4}-\d{2}-\d{2}) (\d{2}:\d{2})[^*]*\*\* \(([a-z][a-z0-9-]*)"#
    )

    /// Run notes are newest first. Archived bullets never participate.
    static func latest(in sections: [ActionSection]) -> RunStamp? {
        guard let footer = sections.first(where: { $0.title.lowercased().contains("run notes") }) else { return nil }
        for bullet in footer.bullets {
            guard let match = pattern.firstMatch(in: bullet, range: NSRange(bullet.startIndex..., in: bullet)),
                  let day = Range(match.range(at: 1), in: bullet),
                  let time = Range(match.range(at: 2), in: bullet),
                  let slotKey = Range(match.range(at: 3), in: bullet) else { continue }
            return RunStamp(day: String(bullet[day]), time: String(bullet[time]), slotKey: String(bullet[slotKey]))
        }
        return nil
    }
}
