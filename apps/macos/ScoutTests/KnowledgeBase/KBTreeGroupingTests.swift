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

    // MARK: - Layout v2: one folder per space

    /// A layout v2 knowledge base: a folder per space holding the per-kind folders, the Scout-wide people and
    /// organizations, and the Scout-wide indexes, queues, ontology and Lab.
    private static func note(_ rel: String) -> KBNode { file(rel) }
    private static func space(_ key: String) -> KBNode {
        dir("knowledge-base/\(key)", [
            dir("knowledge-base/\(key)/projects", [note("knowledge-base/\(key)/projects/the-demo.md"),
                                                    note("knowledge-base/\(key)/projects/projects.md")]),
            dir("knowledge-base/\(key)/topics", [note("knowledge-base/\(key)/topics/a-topic.md")]),
        ])
    }
    private let v2Tree: [KBNode] = [
        Self.folder("lab"),
        Self.folder("ontology"),
        Self.folder("organizations", note: "example-org"),
        Self.folder("people", note: "alex"),
        Self.space("personal"),
        Self.folder("review-queue"),
        Self.space("svj"),
        Self.space("work"),
        Self.file("knowledge-base/decisions-log.md"),
        Self.file("knowledge-base/people.md"),
    ]
    private let spaces: Set<String> = ["work", "personal", "svj"]

    @Test("on layout v2 the spaces come first, the default one leading, then people and organizations")
    func spacesFirst() throws {
        let grouped = KBTreeGrouping.grouped(v2Tree, spaces: spaces)
        #expect(grouped.map(\.name) == ["work", "personal", "svj", "people", "organizations", "Indexes and queues"])
        // Nothing in a space is hidden in the closed group, and no note is lost or listed twice.
        let group = try #require(grouped.last)
        #expect(KBTreeGrouping.isRecordsGroup(group))
        #expect(group.children.map(\.name) == ["lab", "ontology", "review-queue", "decisions-log.md"])
        #expect(grouped.flatMap(\.allFiles).map(\.relativePath).sorted()
                == v2Tree.flatMap(\.allFiles).map(\.relativePath).sorted())
        // The people index is still listed inside people/.
        #expect(grouped[3].children.first?.relativePath == "knowledge-base/people.md")
    }

    @Test("without the spaces (layout v1 rules) the same tree would hide the work space in the closed group")
    func whyTheSpacesAreNeeded() throws {
        let group = try #require(KBTreeGrouping.grouped(v2Tree).last)
        #expect(group.children.map(\.name).contains("work"))
        #expect(group.name == "Scout's records")
    }

    @Test("on layout v2 a note in a space is the owner's, and the Scout-wide pages are Scout's own")
    func recordsOnLayoutV2() {
        for path in ["knowledge-base/work/projects/the-demo/the-demo.md", "knowledge-base/svj/meetings/board/2031-03-04.md",
                     "knowledge-base/personal/a-loose-note.md", "knowledge-base/work/people/alex.md",
                     "knowledge-base/people/alex.md", "knowledge-base/organizations/example-org.md"] {
            #expect(!KBTreeGrouping.isRecord(path, spaces: spaces), "\(path)")
        }
        for path in ["knowledge-base/review-queue/2031-03.md", "knowledge-base/lab/a-thread/a-thread.md",
                     "knowledge-base/ontology/entities/acme.md", "knowledge-base/decisions-log.md",
                     "knowledge-base/field-notes/projects/a.md"] {
            #expect(KBTreeGrouping.isRecord(path, spaces: spaces), "\(path)")
        }
        // Layout v1 (no spaces): a folder the app has no rule for is one of the records, as before.
        #expect(KBTreeGrouping.isRecord("knowledge-base/work/projects/the-demo/the-demo.md"))
        #expect(KBTreeGrouping.isRecord("knowledge-base/organizations/example-org.md"))
    }

    @Test("opening a note in a space opens its folders, never the closed group")
    func openingANoteInASpace() {
        let note = "knowledge-base/work/projects/the-demo.md"
        #expect(KBTreeGrouping.rowsToOpen(for: note, in: v2Tree, spaces: spaces)
                == ["knowledge-base", "knowledge-base/work", "knowledge-base/work/projects"])
        // A note the tree hasn't picked up yet is placed by its path.
        #expect(!KBTreeGrouping.rowsToOpen(for: "knowledge-base/svj/topics/new.md", in: v2Tree, spaces: spaces).contains(records))
        #expect(KBTreeGrouping.rowsToOpen(for: "knowledge-base/review-queue/new.md", in: v2Tree, spaces: spaces).contains(records))
    }

    @Test("the service reads the spaces from disk with the tree, and groups by them")
    @MainActor
    func theServiceGroupsALayoutV2Vault() async throws {
        let fm = FileManager.default
        let vault = fm.temporaryDirectory.appendingPathComponent("KBTreeV2-\(UUID().uuidString)")
        defer { try? fm.removeItem(at: vault) }
        for rel in ["scout/brain/SKILL.md", "scout/records/scout-mistake-audit.md",
                    "knowledge-base/work/projects/the-demo/the-demo.md", "knowledge-base/work/projects/projects.md",
                    "knowledge-base/personal/projects/projects.md", "knowledge-base/zebra/projects/projects.md",
                    "knowledge-base/people/alex.md", "knowledge-base/people.md", "knowledge-base/review-queue.md",
                    "knowledge-base/lab/a-thread/a-thread.md"] {
            let url = vault.appendingPathComponent(rel)
            try fm.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
            try "# note".write(to: url, atomically: true, encoding: .utf8)
        }
        let service = KnowledgeBaseService(scoutDirectory: vault, fileEvents: NoopFS(), drafts: KBDraftStore())
        await service.reparseAndWait()
        #expect(service.spaces == ["work", "personal", "zebra"])
        #expect(service.browseTree.map(\.name) == ["work", "personal", "zebra", "people", "Indexes and queues"])
        service.open("knowledge-base/work/projects/the-demo/the-demo.md")
        #expect(!service.expanded.contains(records))

        // The Projects hub link opens the default space's index, though the stem alone resolves to the last
        // space in the tree; People and Review open the Scout-wide pages.
        #expect(service.resolveWikilink("projects") == "knowledge-base/zebra/projects/projects.md")
        let present = Set(service.tree.flatMap(\.allFiles).map(\.relativePath))
        let links = KBOverviewView.presentQuickLinks(present: present, resolve: service.resolveWikilink)
        #expect(links.map(\.path) == ["knowledge-base/people.md", "knowledge-base/work/projects/projects.md",
                                      "knowledge-base/review-queue.md"])
    }

    @Test("a hub that isn't at its layout path is still found by its name (layout v1, a moved hub)")
    func hubLinksFallBackToTheStem() {
        let present: Set<String> = ["knowledge-base/projects.md", "knowledge-base/hubs/people.md"]
        let byStem = ["projects": "knowledge-base/projects.md", "people": "knowledge-base/hubs/people.md",
                      "issues": "knowledge-base/gone.md"]
        let links = KBOverviewView.presentQuickLinks(present: present, resolve: { byStem[$0] })
        #expect(links.map(\.path) == ["knowledge-base/hubs/people.md", "knowledge-base/projects.md"])
        #expect(links.map(\.label) == ["People", "Projects"])
    }
}
