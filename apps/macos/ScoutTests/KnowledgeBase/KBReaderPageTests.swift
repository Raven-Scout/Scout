import Foundation
import SwiftUI
import Testing
@testable import Scout

/// The Knowledge Base as a place to read: a note is read and commented on
/// in the app and edited in Obsidian; the map and the health report are one
/// click from the page's landing view, which is what changed.
@MainActor
@Suite("Knowledge Base: a page for reading", .serialized)
struct KBReaderPageTests {
    typealias Access = KBEditorView.Access
    typealias Pane = KnowledgeBaseService.OverviewPane

    // MARK: - A note

    @Test("a note has one way to be shown, rendered, and still takes a comment or a small fix")
    func noteIsRead() {
        let note = Access.reader(isLabPage: false, isMarkdown: true)
        #expect(note.modes == [.read], "one mode: no Read / Rich / Source switch")
        #expect(note.canEdit, "a comment to Scout and a fix in place still save")
        #expect(!note.showsLabNotice)
    }

    @Test("a file that isn't a note is plain text, read-only")
    func otherFilesAreReadOnly() {
        let file = Access.reader(isLabPage: false, isMarkdown: false)
        #expect(file.modes == [.source])
        #expect(!file.canEdit)
        #expect(!file.showsLabNotice)
    }

    @Test("a Lab page is as it was: read-only, with its notice")
    func labPagesUnchanged() {
        for isMarkdown in [true, false] {
            #expect(Access.reader(isLabPage: true, isMarkdown: isMarkdown)
                    == Access.for(isLabPage: true, isMarkdown: isMarkdown))
        }
        #expect(!Access.reader(isLabPage: true, isMarkdown: true).canEdit)
    }

    @Test("an open note's header offers Open in Obsidian, and no Save, Reload, mode switch, Rename or Delete")
    func headerIsForReading() async throws {
        let vault = try SmokeVault(); defer { vault.tearDown() }
        let svc = vault.state.knowledgeBaseService
        svc.load()
        await svc.reparseAndWait()
        let alex = try #require(svc.tree.flatMap(\.allFiles).first { $0.displayName == "alex" })

        let editor = KBEditorView(
            node: alex, service: svc, writer: vault.state.knowledgeBaseWriterBox.writer,
            onDeleted: {}, onRenamed: { _ in }, onRenameProblem: { _ in }, onOverview: {},
            linksPanelShown: false, onToggleLinksPanel: {})
            .environmentObject(vault.state.vaultUndo)
        let tree = await LiveAccessibilityTree(editor, size: CGSize(width: 900, height: 700))
        defer { tree.close() }
        let nodes = await tree.nodes { $0.shows("Open in Obsidian") }
        #expect(nodes.shows("Open in Obsidian"))
        #expect(nodes.shows("Note actions"), "Reveal in Finder is still there")
        for gone in ["Save", "Reload", "Rich", "Source", "Rename", "Delete"] {
            #expect(!nodes.shows(gone), "\(gone) is still in the header")
        }
    }

    // MARK: - The page with no note open

    @Test("the page starts on what changed, and every visit starts there again")
    func startsOnWhatChanged() {
        let svc = KnowledgeBaseService(scoutDirectory: URL(fileURLWithPath: "/vault"), fileEvents: NoopFS(),
                                       drafts: KBDraftStore())
        #expect(svc.overviewPane == .changes)
        svc.overviewPane = .map
        svc.pageOpened()
        #expect(svc.overviewPane == .changes)
        svc.overviewPane = .health
        svc.pageOpened()
        #expect(svc.overviewPane == .changes)
    }

    @Test("the map and the health report are links from the landing view, and from each other")
    func quietLinkRow() {
        #expect(KBOverviewView.links(from: .changes) == [.map, .health])
        #expect(KBOverviewView.links(from: .map) == [.health])
        #expect(KBOverviewView.links(from: .health) == [.map])
        #expect(KBOverviewView.title(.changes) == "New and changed")
        #expect(KBOverviewView.title(.map) == "Map")
        #expect(KBOverviewView.title(.health) == "Note health")
    }

    @Test("the landing view renders with no feed, and so does each pane behind its link")
    func panesRender() async throws {
        let vault = try SmokeVault(); defer { vault.tearDown() }
        let svc = vault.state.knowledgeBaseService
        svc.load()
        await svc.reparseAndWait()
        let size = CGSize(width: 800, height: 600)
        for pane in [Pane.changes, .health, .map] {
            svc.overviewPane = pane
            ViewHost.render(KBOverviewView(service: svc, onNavigate: { _ in }), size: size)
        }
        svc.overviewPane = .changes
    }
}
