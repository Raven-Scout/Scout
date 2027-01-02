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

    // MARK: - Used in the Lab

    static let uses = [LabUse(slug: "refresh-savings", title: "What a refresh saves"),
                       LabUse(slug: "summary-drift", title: "Keeping cached summaries honest")]

    /// The Knowledge Base on an open note with no frontmatter and no privacy or change services,
    /// so its trust line has nothing to say.
    private func openNote(uses: [String: [LabUse]], open: @escaping (String) -> Void)
        async throws -> (live: LiveAccessibilityTree, tearDown: () -> Void) {
        let root = FileManager.default.temporaryDirectory
            .appendingPathComponent("lab-uses-\(UUID().uuidString)", isDirectory: true)
            .resolvingSymlinksInPath()
        let note = root.appendingPathComponent("knowledge-base/people/alex.md")
        try FileManager.default.createDirectory(at: note.deletingLastPathComponent(), withIntermediateDirectories: true)
        try "# Alex\n\nLeads the demo.\n".write(to: note, atomically: true, encoding: .utf8)
        let state = AppState(configuration: .testing(scoutDirectory: root, runner: RuleBasedRunner()))
        state.knowledgeBaseService.load()
        await state.knowledgeBaseService.reparseAndWait()
        state.knowledgeBaseService.selectedPath = "knowledge-base/people/alex.md"
        let live = await LiveAccessibilityTree(KnowledgeBaseView(labUses: uses, openLabThread: open)
            .environmentObject(state)
            .environmentObject(state.vaultUndo)
            .environmentObject(state.knowledgeBaseService)
            .environmentObject(state.knowledgeBaseWriterBox))
        return (live, { live.close(); try? FileManager.default.removeItem(at: root) })
    }

    @Test("a note names the Lab threads that use it, in the order given, and each opens")
    func usedInTheLab() async throws {
        var opened: [String] = []
        let page = try await openNote(uses: ["knowledge-base/people/alex.md": Self.uses]) { opened.append($0) }
        defer { page.tearDown() }
        let nodes = await page.live.elements(until: { $0.shows(LabListCopy.usedInTheLab) })
        let words = try #require(nodes.firstIndex {
            $0.label == LabListCopy.usedInTheLab || $0.value == LabListCopy.usedInTheLab })
        let first = try #require(nodes.firstIndex { $0.label == "Open What a refresh saves" })
        let second = try #require(nodes.firstIndex { $0.label == "Open Keeping cached summaries honest" })
        #expect(words < first && first < second)
        #expect(await page.live.press("Open Keeping cached summaries honest"))
        #expect(await page.live.press("Open What a refresh saves"))
        #expect(try await WindowEvents.wait { opened.count == 2 })
        #expect(opened == ["summary-drift", "refresh-savings"])
    }

    @Test("a note no thread uses has no Lab line")
    func notUsedInTheLab() async throws {
        let page = try await openNote(uses: ["knowledge-base/people/priya.md": Self.uses]) { _ in }
        defer { page.tearDown() }
        let nodes = await page.live.elements(until: { $0.shows("Open in Obsidian") })
        #expect(nodes.shows("Open in Obsidian"))
        #expect(!nodes.shows(LabListCopy.usedInTheLab))
    }

    @Test("long thread names wrap inside the page")
    func labUsesWrap() {
        let long = (1...4).map { LabUse(slug: "t\($0)", title: "A thread with a long name about cached summaries \($0)") }
        let narrow = CGSize(width: 300, height: 400)
        let one = LayoutHarness.size(of: KBEditorView.labUsesView([Self.uses[0]]) { _ in }, proposing: narrow)
        let many = LayoutHarness.size(of: KBEditorView.labUsesView(long) { _ in }, proposing: narrow)
        #expect(many.width <= 300.5)
        #expect(many.height > one.height * 2)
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
