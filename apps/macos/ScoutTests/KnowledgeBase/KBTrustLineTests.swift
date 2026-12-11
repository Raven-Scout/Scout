import Foundation
import SwiftUI
import Testing
@testable import Scout

/// The trust line under an open note's name (`KBTrustLine`): the privacy
/// lock, who last changed the note and why, and when it was last verified,
/// each said only when known; and the comments to Scout still in the note.
@MainActor
@Suite("KB trust line")
struct KBTrustLineTests {
    static let utc: Calendar = {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = TimeZone(identifier: "UTC")!
        return calendar
    }()
    static let english = Locale(identifier: "en_US")

    static func date(_ y: Int, _ m: Int, _ d: Int, _ h: Int = 12) -> Date {
        utc.date(from: DateComponents(year: y, month: m, day: d, hour: h))!
    }

    static let now = date(2026, 3, 10, 15)

    static func entry(_ id: String, source: KBChangeSource = .workSession, at newest: Date,
                      sentence: String = "Corrected the notes",
                      notes: [String] = [], records: [String] = []) -> KBChangeEntry {
        KBChangeEntry(id: id, source: source, newest: newest, oldest: newest, sentence: sentence, saves: 1,
                      notes: notes.map { .init(path: $0, isPrivate: false) },
                      records: records.map { .init(path: $0, isPrivate: false) })
    }

    private func line(isPrivate: Bool = false, verified: String? = nil, change: KBChangeEntry? = nil) -> KBTrustLine {
        KBTrustLine.make(isPrivate: isPrivate, lastVerified: verified, lastChange: change, now: Self.now,
                         calendar: Self.utc, locale: Self.english)
    }

    // MARK: - Each part, with and without

    @Test("with nothing known, the trust line says nothing")
    func empty() {
        let l = line()
        #expect(l.isEmpty)
        #expect(!l.isPrivate)
        #expect(l.change == nil)
        #expect(l.verified == nil)
    }

    @Test("a private note shows the lock; any other note shows none")
    func privacy() {
        #expect(line(isPrivate: true).isPrivate)
        #expect(!line(isPrivate: true).isEmpty)
        #expect(!line(isPrivate: false).isPrivate)
        #expect(KBTrustLine.privateWords == "Private")
    }

    @Test("the last change names when, who and why")
    func lastChange() throws {
        let change = Self.entry("a", at: Self.date(2026, 3, 10, 9))
        let words = try #require(line(change: change).change)
        #expect(words.hasPrefix("Changed today "))
        #expect(words.hasSuffix(" · Work session: Corrected the notes"))
        // A day other than today or yesterday keeps its capital.
        let older = try #require(line(change: Self.entry("b", at: Self.date(2026, 2, 1))).change)
        #expect(older.hasPrefix("Changed Feb 1, "))
        // A change with no description still says who.
        let bare = try #require(line(change: Self.entry("c", at: Self.date(2026, 3, 9), sentence: " ")).change)
        #expect(bare.hasPrefix("Changed yesterday "))
        #expect(bare.hasSuffix(" · Work session"))
        #expect(line(change: nil).change == nil)
    }

    @Test("the last change is the newest entry that touched the note, a record or not")
    func latestChangeForPath() {
        let path = "knowledge-base/people/alex.md"
        let entries = [
            Self.entry("old", at: Self.date(2026, 3, 1), notes: [path]),
            Self.entry("new", at: Self.date(2026, 3, 8), notes: ["knowledge-base/people/priya.md", path]),
            Self.entry("other", at: Self.date(2026, 3, 9), notes: ["knowledge-base/people/sam.md"]),
            Self.entry("log", at: Self.date(2026, 3, 5), records: ["knowledge-base/session-log/week.md"]),
        ]
        #expect(KBTrustLine.latestChange(for: path, in: entries)?.id == "new")
        #expect(KBTrustLine.latestChange(for: "knowledge-base/session-log/week.md", in: entries)?.id == "log")
        #expect(KBTrustLine.latestChange(for: "knowledge-base/topics/none.md", in: entries) == nil)
        #expect(KBTrustLine.latestChange(for: path, in: []) == nil)
    }

    @Test("last verified comes from the note's own frontmatter, in a few spellings")
    func lastVerifiedFromFrontmatter() {
        #expect(KBTrustLine.lastVerified(in: "---\ntype: person\nlast_verified: 2026-03-01\n---\n# Alex\n") == "2026-03-01")
        #expect(KBTrustLine.lastVerified(in: "---\nlast-verified: \"2026-03-01\"\n---\n") == "2026-03-01")
        #expect(KBTrustLine.lastVerified(in: "---\nLast_Verified: '2026-03-01'\n---\n") == "2026-03-01")
        // Not frontmatter: the key in the body, a note without frontmatter, an empty value.
        #expect(KBTrustLine.lastVerified(in: "# Alex\n\nlast_verified: 2026-03-01\n") == nil)
        #expect(KBTrustLine.lastVerified(in: "---\ntype: person\n---\nlast_verified: 2026-03-01\n") == nil)
        #expect(KBTrustLine.lastVerified(in: "---\nlast_verified:\n---\n") == nil)
        #expect(KBTrustLine.lastVerified(in: "") == nil)
    }

    @Test("a verified date reads as a date; anything else is shown as written")
    func verifiedWords() {
        #expect(line(verified: "2026-03-01").verified == "Last verified Mar 1, 2026")
        #expect(line(verified: "2026-03-01T10:00:00Z").verified == "Last verified Mar 1, 2026")
        #expect(line(verified: "early March").verified == "Last verified early March")
        #expect(line(verified: nil).verified == nil)
        #expect(!line(verified: "2026-03-01").isEmpty)
    }

    @Test("all three parts together")
    func allParts() {
        let l = line(isPrivate: true, verified: "2026-03-01", change: Self.entry("a", at: Self.date(2026, 3, 10, 9)))
        #expect(l.isPrivate)
        #expect(l.verified != nil)
        #expect(l.change != nil)
    }

    @Test("the trust line's view hosts at every combination of its parts",
          arguments: [0, 1, 2, 3, 4, 5, 6, 7])
    func viewHosts(mask: Int) {
        let l = line(isPrivate: mask & 1 != 0, verified: mask & 2 != 0 ? "2026-03-01" : nil,
                     change: mask & 4 != 0 ? Self.entry("a", at: Self.date(2026, 3, 10, 9)) : nil)
        let size = LayoutHarness.size(of: KBEditorView.trustLineView(l), proposing: CGSize(width: 380, height: 200))
        #expect(size.width <= 380.5)
        #expect(l.isEmpty == (mask == 0))
    }

    // MARK: - Comments to Scout

    @Test("open comments to Scout are listed in reading order; marker text in code isn't one")
    func openComments() {
        let note = """
        # Alex

        Leads the demo.

        //==<< on "Leads the demo.": Is this still true? >>==//

        ```
        //==<< not a comment, an example >>==//
        ```

        //==<< Add the new team >>==//
        """
        let comments = KBTrustLine.openComments(in: note)
        #expect(comments.count == 2)
        #expect(comments.first?.quote == "Leads the demo.")
        #expect(comments.first?.comment == "Is this still true?")
        #expect(comments.map(\.comment).last == "Add the new team")
        #expect(comments.last?.quote == nil)
        #expect(comments.first.map { $0.line < comments[1].line } == true)
        #expect(KBTrustLine.openComments(in: "# Alex\n\nNo comments.\n").isEmpty)
        #expect(KBTrustLine.commentsHeading(1) == "1 comment waiting for Scout")
        #expect(KBTrustLine.commentsHeading(3) == "3 comments waiting for Scout")
    }
}
