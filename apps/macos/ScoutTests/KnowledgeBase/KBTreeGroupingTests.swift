import Foundation
import Testing
@testable import Scout

/// The tree's top level: the knowledge folders first in a fixed order, the
/// rest in one closed "Scout's records" group, and a note opened inside
/// that group opens it.
@Suite("KB tree grouping")
struct KBTreeGroupingTests {
    private static func file(_ rel: String) -> KBNode {
        KBNode(kind: .file, url: URL(fileURLWithPath: "/vault/\(rel)"), relativePath: rel,
               name: (rel as NSString).lastPathComponent, ext: "md", children: [])
    }

    private static func dir(_ rel: String, _ children: [KBNode]) -> KBNode {
        KBNode(kind: .directory, url: URL(fileURLWithPath: "/vault/\(rel)"), relativePath: rel,
               name: (rel as NSString).lastPathComponent, ext: "", children: children)
    }

    /// A folder holding one note, `<folder>/<note>.md`.
    private static func folder(_ name: String, note: String = "a-note") -> KBNode {
        dir("knowledge-base/\(name)", [file("knowledge-base/\(name)/\(note).md")])
    }

    // As the service builds it: folders first, then loose notes, each by name.
    private let tree: [KBNode] = [
        Self.folder("field-notes"),          // a folder the app has no rule for
        Self.folder("kg-audits"),
        Self.folder("lab"),
        Self.folder("people", note: "alex"),
        Self.folder("personal"),
        Self.folder("projects", note: "the-demo"),
        Self.folder("session-log", note: "week-one"),
        Self.folder("sources"),
        Self.folder("topics"),
        Self.file("knowledge-base/people.md"),
        Self.file("knowledge-base/scratch.md"),
    ]

    private let records = KBTreeGrouping.recordsPath

    /// A service that reads nothing: only what the page was showing matters here.
    @MainActor
    private static func service() -> KnowledgeBaseService {
        KnowledgeBaseService(scoutDirectory: URL(fileURLWithPath: "/vault"), fileEvents: NoopFS(),
                             drafts: KBDraftStore())
    }

    // MARK: - Which folder goes where

    @Test("the knowledge folders come first, in a fixed order, whatever the alphabet says")
    func knowledgeFoldersFirst() {
        let grouped = KBTreeGrouping.grouped(tree)
        #expect(grouped.map(\.name) == ["projects", "people", "topics", "sources", "personal",
                                        KBTreeGrouping.recordsTitle])
        #expect(grouped.last?.name == "Scout's records")
        #expect(grouped.last?.isDirectory == true)
    }

    @Test("everything else is inside the records group, in the tree's own order")
    func restGoesInRecords() throws {
        let group = try #require(KBTreeGrouping.grouped(tree).last)
        #expect(KBTreeGrouping.isRecordsGroup(group))
        #expect(group.children.map(\.name) == ["field-notes", "kg-audits", "lab", "session-log", "scratch.md"])
        // Nothing is lost or doubled by the regrouping.
        let before = Set(tree.flatMap(\.allFiles).map(\.relativePath))
        let after = KBTreeGrouping.grouped(tree).flatMap(\.allFiles).map(\.relativePath)
        #expect(Set(after) == before)
        #expect(after.count == before.count)
    }

    @Test("a knowledge folder's index page kept beside it is listed first inside that folder")
    func indexPageGoesInItsFolder() throws {
        let grouped = KBTreeGrouping.grouped(tree)
        let people = try #require(grouped.first { $0.name == "people" })
        #expect(people.children.map(\.relativePath) == ["knowledge-base/people.md", "knowledge-base/people/alex.md"])
        #expect(people.relativePath == "knowledge-base/people")
        // Opening it opens that folder, and leaves the records group closed.
        #expect(KBTreeGrouping.rowsToOpen(for: "knowledge-base/people.md", in: tree)
                == ["knowledge-base", "knowledge-base/people"])
        #expect(KBTreeKeyboard.ancestors(of: "knowledge-base/people.md", in: grouped) == ["knowledge-base/people"])
        // With no such folder, a note of that name is a loose note like any other.
        let without = tree.filter { $0.name != "people" }
        let group = try #require(KBTreeGrouping.grouped(without).last)
        #expect(group.children.map(\.name).contains("people.md"))
        #expect(KBTreeGrouping.rowsToOpen(for: "knowledge-base/people.md", in: without).contains(records))
    }

    @Test("a folder the app has no rule for goes in the records group")
    func unknownFolder() {
        #expect(KBTreeGrouping.knowledgeGroup(ofFolder: "knowledge-base/field-notes") == nil)
        #expect(KBTreeGrouping.knowledgeGroup(ofTopLevel: Self.folder("field-notes")) == nil)
        #expect(KBTreeGrouping.isRecord("knowledge-base/field-notes/a-note.md"))
    }

    @Test("the folders are told apart by the rule that colours the map")
    func followsEntityGroups() {
        #expect(KBTreeGrouping.knowledgeGroup(ofFolder: "knowledge-base/projects") == .projects)
        #expect(KBTreeGrouping.knowledgeGroup(ofFolder: "knowledge-base/People") == .people)
        #expect(KBTreeGrouping.knowledgeGroup(ofFolder: "knowledge-base/topics") == .topics)
        #expect(KBTreeGrouping.knowledgeGroup(ofFolder: "knowledge-base/sources") == .sources)
        #expect(KBTreeGrouping.knowledgeGroup(ofFolder: "knowledge-base/personal") == .personal)
        // Scout's own: logs, audits, queues, the Lab.
        for name in ["session-log", "enrichment-qa-log", "scout-mistake-audit", "kg-audits",
                     "research-queue", "review-queue", "lab", "ontology"] {
            #expect(KBTreeGrouping.knowledgeGroup(ofFolder: "knowledge-base/\(name)") == nil, "\(name)")
        }
        // A loose note at the top is never a knowledge folder.
        #expect(KBTreeGrouping.knowledgeGroup(ofTopLevel: Self.file("knowledge-base/people.md")) == nil)
    }

    @Test("only the top level is regrouped: a folder inside a knowledge folder stays there")
    func nestedFoldersStay() throws {
        let nested = [Self.dir("knowledge-base/projects", [
            Self.dir("knowledge-base/projects/archive", [Self.file("knowledge-base/projects/archive/old-demo.md")]),
            Self.file("knowledge-base/projects/the-demo.md"),
        ]), Self.file("knowledge-base/scratch.md")]
        let grouped = KBTreeGrouping.grouped(nested)
        #expect(grouped.first?.children.map(\.name) == ["archive", "the-demo.md"])
        #expect(!KBTreeGrouping.isRecord("knowledge-base/projects/archive/old-demo.md"))
        // And a "people" folder inside an unknown one doesn't rescue it.
        #expect(KBTreeGrouping.isRecord("knowledge-base/field-notes/people/sam.md"))
    }

    @Test("a tree with no knowledge folder is drawn as it is")
    func noKnowledgeFolders() {
        let flat = [Self.folder("field-notes"), Self.file("knowledge-base/scratch.md")]
        #expect(KBTreeGrouping.grouped(flat) == flat)
        #expect(KBTreeGrouping.grouped([]).isEmpty)
    }

    @Test("with nothing to put in it, the records group isn't drawn")
    func noRecords() {
        let only = [Self.folder("people", note: "alex"), Self.folder("projects", note: "the-demo")]
        #expect(KBTreeGrouping.grouped(only).map(\.name) == ["projects", "people"])
    }

    // MARK: - Closed until asked for, opened by what points into it

    @Test("the records group starts closed: none of its rows are drawn")
    @MainActor
    func recordsStartClosed() {
        let service = Self.service()
        #expect(service.expanded.isEmpty)
        let rows = KBTreeKeyboard.visibleRows(KBTreeGrouping.grouped(tree), expanded: service.expanded)
        #expect(rows.map(\.node.name) == ["projects", "people", "topics", "sources", "personal", "Scout's records"])
        // One click (or Return) on the row brings its contents back.
        let opened = KBTreeKeyboard.handle(.toggle, cursor: records, nodes: KBTreeGrouping.grouped(tree), expanded: [])
        #expect(opened.expanded == [records])
        let shown = KBTreeKeyboard.visibleRows(KBTreeGrouping.grouped(tree), expanded: opened.expanded)
        #expect(shown.contains { $0.node.name == "session-log" && $0.parent == records })
    }

    @Test("the rows to open for a note inside the records group include the group")
    func rowsToOpenForARecord() {
        let note = "knowledge-base/session-log/week-one.md"
        let rows = KBTreeGrouping.rowsToOpen(for: note, in: tree)
        #expect(rows == [records, "knowledge-base", "knowledge-base/session-log"])
        #expect(KBTreeKeyboard.visibleRows(KBTreeGrouping.grouped(tree), expanded: rows)
            .contains { $0.node.relativePath == note })
        #expect(KBTreeGrouping.rowsToOpen(for: "knowledge-base/scratch.md", in: tree) == [records, "knowledge-base"])
        // A knowledge note leaves the group alone.
        #expect(KBTreeGrouping.rowsToOpen(for: "knowledge-base/people/alex.md", in: tree)
                == ["knowledge-base", "knowledge-base/people"])
    }

    @Test("a note the tree doesn't hold yet is placed by its path")
    func rowsToOpenForANewNote() {
        // Just created, the scan hasn't landed: a loose note, one in a new
        // unknown folder, one in a folder already in the group.
        #expect(KBTreeGrouping.rowsToOpen(for: "knowledge-base/brand-new.md", in: tree).contains(records))
        #expect(KBTreeGrouping.rowsToOpen(for: "knowledge-base/new-folder/first.md", in: tree).contains(records))
        #expect(KBTreeGrouping.rowsToOpen(for: "knowledge-base/session-log/week-two.md", in: tree)
                == [records, "knowledge-base", "knowledge-base/session-log"])
        // A new note in a knowledge folder doesn't open the group.
        #expect(!KBTreeGrouping.rowsToOpen(for: "knowledge-base/topics/a-new-topic.md", in: tree).contains(records))
    }

    @Test("opening a note inside the records group opens the group and its folder")
    @MainActor
    func openingARecordOpensTheGroup() {
        let service = Self.service()
        let note = "knowledge-base/session-log/week-one.md"
        service.open(note)   // what a link, a search hit or the map does
        #expect(service.selectedPath == note)
        #expect(service.expanded == [records, "knowledge-base", "knowledge-base/session-log"])
    }

    @Test("a loose note at the top opens the group; a knowledge note leaves it closed")
    @MainActor
    func looseNoteAndKnowledgeNote() {
        let service = Self.service()
        service.open("knowledge-base/people/alex.md")
        #expect(!service.expanded.contains(records))
        #expect(service.expanded.contains("knowledge-base/people"))
        service.open("knowledge-base/scratch.md")
        #expect(service.expanded.contains(records))
        // Folders opened earlier stay open.
        #expect(service.expanded.contains("knowledge-base/people"))
    }

    @Test("the rows holding a note include the records group, outermost first")
    func ancestorsThroughTheGroup() {
        let grouped = KBTreeGrouping.grouped(tree)
        #expect(KBTreeKeyboard.ancestors(of: "knowledge-base/session-log/week-one.md", in: grouped)
                == [records, "knowledge-base/session-log"])
        #expect(KBTreeKeyboard.ancestors(of: "knowledge-base/scratch.md", in: grouped) == [records])
        #expect(KBTreeKeyboard.ancestors(of: "knowledge-base/people/alex.md", in: grouped)
                == ["knowledge-base/people"])
    }

    @Test("← from a row inside the group steps out to the group")
    func leftStepsOutToTheGroup() {
        let grouped = KBTreeGrouping.grouped(tree)
        let out = KBTreeKeyboard.handle(.left, cursor: "knowledge-base/scratch.md", nodes: grouped, expanded: [records])
        #expect(out.cursor == records)
        #expect(out.open == nil)
    }

    @Test("the closed group still says it holds an unsaved draft")
    func draftInsideTheGroup() throws {
        let group = try #require(KBTreeGrouping.grouped(tree).last)
        #expect(KBTreeGrouping.containsDraft(under: group, in: ["knowledge-base/session-log/week-one.md"]))
        #expect(KBTreeGrouping.containsDraft(under: group, in: ["knowledge-base/scratch.md"]))
        #expect(!KBTreeGrouping.containsDraft(under: group, in: ["knowledge-base/people/alex.md"]))
        // An ordinary folder keeps the path rule.
        #expect(KBTreeGrouping.containsDraft(under: Self.folder("people", note: "alex"),
                                             in: ["knowledge-base/people/alex.md"]))
    }
}
