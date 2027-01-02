import Foundation

/// What `scoutctl try --json` found on this Mac before any tool is connected,
/// for setup's optional "A first look" step. The engine reads, removes what
/// looks secret, and ranks; this is only what the step shows.
///
/// `first-look.json` in the engine's contract fixtures holds one of each
/// document the app can get (root CLAUDE.md).
nonisolated struct FirstLook: Equatable, Sendable {
    // The two choices about this step, kept together so either is a one-word change.

    /// Whether setup offers the step at all.
    static let offeredInSetup = true
    /// Whether "Let Scout read these" starts ticked. Off: nothing is read until the user ticks it.
    static let readingTickedByDefault = false

    static let schemaVersion = 1

    struct Item: Decodable, Equatable, Sendable {
        let id: String
        let kind: String
        let text: String
        let ref: String
        let at: String
    }

    struct Project: Decodable, Equatable, Sendable {
        let project: String
        let items: [Item]
    }

    struct Source: Decodable, Equatable, Sendable {
        let name: String
        let counts: [String: Int]
        let skipped: String?
        let unreadable: [String]
    }

    /// One snippet exactly as Claude would get it.
    struct Snippet: Decodable, Equatable, Sendable {
        let id: String
        let project: String
        let kind: String
        let text: String
        let age: String
    }

    struct Entry: Decodable, Equatable, Sendable {
        let title: String
        let body: String
        let refs: [String]
    }

    struct Briefing: Decodable, Equatable, Sendable {
        let focus: [Entry]
        let todo: [Entry]
        let watching: [Entry]
    }

    private struct Document: Decodable {
        let schema_version: Int
        let sources: [Source]
        let top: [Project]
        let payload: [Snippet]?
        let briefing: Briefing?
        let briefing_by: String?
        let claude_skipped: String?
        let write_error: String?
        let write_refused: String?
    }

    let sources: [Source]
    /// Best first, grouped by project, as the engine ranked them.
    let top: [Project]
    /// All of what would go to Claude; only the dry run that fills the list says it.
    var snippets: [Snippet]
    /// Only one Claude wrote; the engine's local one adds nothing to the list.
    let briefing: Briefing?
    /// Why Claude wrote nothing, when it was asked.
    let claudeSkipped: String?
    let writeError: String?
    let writeRefused: String?
    /// The engine's own record of this look, handed back with `--look` so that
    /// what is sent or kept is what was shown. Never read here.
    let saved: Data?

    static func parse(_ data: Data) -> FirstLook? {
        guard let doc = try? JSONDecoder().decode(Document.self, from: data), doc.schema_version == schemaVersion else { return nil }
        let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any]
        return FirstLook(
            sources: doc.sources, top: doc.top, snippets: doc.payload ?? [],
            briefing: doc.briefing_by == "claude" ? doc.briefing : nil,
            claudeSkipped: doc.claude_skipped, writeError: doc.write_error, writeRefused: doc.write_refused,
            saved: (object?["look"] as? [String: Any]).flatMap { try? JSONSerialization.data(withJSONObject: $0) })
    }

    // MARK: words

    /// What the ask for a briefing says has gone to Claude. "Nothing" is true only before the
    /// first try: one that timed out had already sent the snippets.
    static func sendingWords(count: Int, asking: Bool, askedBefore: Bool) -> String {
        let snippets = count == 1 ? "1 short snippet" : "\(count) short snippets"
        if asking { return "Sending \(snippets) to Claude through your own Claude account." }
        let sent = askedBefore ? "An earlier try may already have sent some of this." : "Nothing has been sent yet."
        return "Claude can turn this into a short briefing. \(sent) If you say yes, \(snippets) go to Claude through your own Claude account. Scout has taken out what it recognises as passwords, keys and email addresses, but it can miss some, and names stay in."
    }

    /// Under "Start my Scout folder with this list".
    static let keepWords = "Setup then puts it in today's action items, with a page for each project. Scout's runs read that folder, so Claude gets the list at the first run, even if you didn't send it here."

    /// "3 Claude Code sessions · 1 git project · 2 notes", with nothing for a source that had none.
    var foundLine: String? {
        let names = [("sessions", "sessions", "Claude Code session"), ("git", "repos", "git project"), ("notes", "files", "note")]
        let parts = names.compactMap { source, key, noun -> String? in
            guard let n = sources.first(where: { $0.name == source })?.counts[key], n > 0 else { return nil }
            return n == 1 ? "1 \(noun)" : "\(n) \(noun)s"
        }
        return parts.isEmpty ? nil : parts.joined(separator: " · ")
    }

    /// What the look missed, so a short list isn't taken for all there is.
    var missedLines: [String] {
        let folders = sources.flatMap(\.unreadable)
        var lines: [String] = []
        if !folders.isEmpty { lines.append("Scout couldn't read \(folders.joined(separator: ", ")). macOS may be blocking it.") }
        if sources.contains(where: { $0.skipped != nil }) { lines.append("Scout didn't get through everything, so this list may be incomplete.") }
        return lines
    }

    /// Where an item came from and how old it is: "notes/today.md:4 · 20 h ago".
    static func origin(of item: Item, now: Date) -> String {
        // A session's ref repeats the item's own words.
        let place = item.kind.hasPrefix("session") ? "Claude Code session" : item.ref
        return [place, age(of: item.at, now: now)].compactMap { $0 }.filter { !$0.isEmpty }.joined(separator: " · ")
    }

    static func age(of at: String, now: Date) -> String? {
        // The engine writes fractions of a second only when there are any; the formatter wants one or the other.
        let whole = at.replacingOccurrences(of: #"\.\d+"#, with: "", options: .regularExpression)
        guard let date = ISO8601DateFormatter().date(from: whole) else { return nil }
        let hours = Int(max(0, now.timeIntervalSince(date)) / 3600)
        return hours < 24 ? "\(max(1, hours)) h ago" : "\(hours / 24) d ago"
    }
}
