import Foundation
import SwiftUI
import Testing
@testable import Scout

/// Lab pages (`knowledge-base/lab/`) are read-only in the Knowledge Base: the
/// Lab tab changes them, through the engine. The writer refuses every change
/// to one before touching it, a rename elsewhere leaves the links in them as
/// written, no draft is kept for one, and the editor shows a notice in place
/// of its edit controls (`KBLabPages`).
@Suite("KB — Lab pages are read-only")
struct KBLabReadOnlyWriterTests {

    private final class Commits: GitServiceProtocol, @unchecked Sendable {
        private let lock = NSLock()
        private var _all: [[String]] = []
        var all: [[String]] { lock.lock(); defer { lock.unlock() }; return _all }
        func commitPaths(_ relPaths: [String], message: String) async throws {
            lock.lock(); _all.append(relPaths); lock.unlock()
        }
    }

    private static let page = "# Thread x\n\n- Owner comment by Alex.\n\nSee [[alex]].\n"

    /// knowledge-base/lab/x/x.md (a thread's front page, linking to alex),
    /// people/alex.md, and hub.md linking to alex.
    private func makeVault() throws -> URL {
        let root = FileManager.default.temporaryDirectory
            .appendingPathComponent("kb-lab-ro-\(UUID().uuidString)").resolvingSymlinksInPath()
        let kb = root.appendingPathComponent("knowledge-base")
        try FileManager.default.createDirectory(at: kb.appendingPathComponent("lab/x"), withIntermediateDirectories: true)
        try FileManager.default.createDirectory(at: kb.appendingPathComponent("people"), withIntermediateDirectories: true)
        try Self.page.write(to: kb.appendingPathComponent("lab/x/x.md"), atomically: true, encoding: .utf8)
        try "# Alex\n".write(to: kb.appendingPathComponent("people/alex.md"), atomically: true, encoding: .utf8)
        try "Owner: [[alex]].\n".write(to: kb.appendingPathComponent("hub.md"), atomically: true, encoding: .utf8)
        return root
    }

    private func bytes(_ url: URL) throws -> Data { try Data(contentsOf: url) }

    @Test("an edit, a delete and a rename of a Lab page are refused, and its bytes stay as they were")
    func labPageRefused() async throws {
        let root = try makeVault(); defer { try? FileManager.default.removeItem(at: root) }
        let lab = root.appendingPathComponent("knowledge-base/lab/x/x.md")
        let before = try bytes(lab)
        let git = Commits()
        let writer = KnowledgeBaseFileWriter(scoutDirectory: root, gitService: git)

        await #expect(throws: KBWriterError.labPage("x.md")) {
            try await writer.save(fileURL: lab, contents: "# Thread x\n", baselineContents: Self.page, label: "x")
        }
        await #expect(throws: KBWriterError.labPage("x.md")) {
            try await writer.delete(fileURL: lab, label: "x")
        }
        await #expect(throws: KBWriterError.labPage("x.md")) {
            try await writer.renameUpdatingLinks(fileURL: lab, to: "y", links: nil)
        }
        await #expect(throws: KBWriterError.labPage("x.md")) {
            try await writer.rename(fileURL: lab, to: "y")
        }
        #expect(try bytes(lab) == before)
        #expect(!FileManager.default.fileExists(atPath: lab.deletingLastPathComponent().appendingPathComponent("y.md").path))
        #expect(git.all.isEmpty)
    }

    @Test("the Lab folder itself can't be deleted or renamed, and no note is created in it")
    func labFolderRefused() async throws {
        let root = try makeVault(); defer { try? FileManager.default.removeItem(at: root) }
        let kb = root.appendingPathComponent("knowledge-base")
        let labFolder = kb.appendingPathComponent("lab")
        let writer = KnowledgeBaseFileWriter(scoutDirectory: root, gitService: nil)

        await #expect(throws: KBWriterError.labPage("lab")) { try await writer.delete(fileURL: labFolder, label: "lab") }
        await #expect(throws: KBWriterError.labPage("lab")) { try await writer.rename(fileURL: labFolder, to: "lab-old") }
        await #expect(throws: KBWriterError.labPage("x")) {
            try await writer.createFile(in: labFolder.appendingPathComponent("x"), name: "notes", initialContents: "# notes\n")
        }
        #expect(FileManager.default.fileExists(atPath: labFolder.appendingPathComponent("x/x.md").path))
        #expect(!FileManager.default.fileExists(atPath: kb.appendingPathComponent("lab-old").path))
        #expect(!FileManager.default.fileExists(atPath: labFolder.appendingPathComponent("x/notes.md").path))
    }

    @Test("a differently cased path is still the Lab")
    func casing() async throws {
        let root = try makeVault(); defer { try? FileManager.default.removeItem(at: root) }
        let kb = root.appendingPathComponent("knowledge-base")
        let writer = KnowledgeBaseFileWriter(scoutDirectory: root, gitService: nil)
        // The Mac's disk ignores case: LAB/x/x.md is the same file.
        let shouted = kb.appendingPathComponent("LAB/x/x.md")
        await #expect(throws: KBWriterError.labPage("x.md")) {
            try await writer.save(fileURL: shouted, contents: "gone\n", baselineContents: Self.page, label: "x")
        }
        #expect(try String(contentsOf: kb.appendingPathComponent("lab/x/x.md"), encoding: .utf8) == Self.page)
    }

    @Test("undo or redo never writes a Lab page")
    func restoreRefused() async throws {
        let root = try makeVault(); defer { try? FileManager.default.removeItem(at: root) }
        let lab = root.appendingPathComponent("knowledge-base/lab/x/x.md")
        let change = try #require(VaultChange(
            actionName: "Edit Note",
            before: [FileSnapshot(url: lab, data: Data("old\n".utf8))],
            after: [FileSnapshot(url: lab, data: try bytes(lab))]))
        let writer = KnowledgeBaseFileWriter(scoutDirectory: root, gitService: nil)
        await #expect(throws: KBWriterError.labPage("x.md")) { try await writer.restore(change, .undo) }
        #expect(try String(contentsOf: lab, encoding: .utf8) == Self.page)
    }

    @Test("a page outside the Lab is still saved, renamed and deleted")
    func otherPagesStillEditable() async throws {
        let root = try makeVault(); defer { try? FileManager.default.removeItem(at: root) }
        let kb = root.appendingPathComponent("knowledge-base")
        let alex = kb.appendingPathComponent("people/alex.md")
        let git = Commits()
        let writer = KnowledgeBaseFileWriter(scoutDirectory: root, gitService: git)

        try await writer.save(fileURL: alex, contents: "# Alex\n\nLeads the team.\n", baselineContents: "# Alex\n", label: "alex")
        #expect(try String(contentsOf: alex, encoding: .utf8) == "# Alex\n\nLeads the team.\n")
        let moved = try await writer.rename(fileURL: alex, to: "alexandra")
        #expect(moved.lastPathComponent == "alexandra.md")
        try await writer.delete(fileURL: moved, label: "alexandra")
        #expect(!FileManager.default.fileExists(atPath: moved.path))
        // A note named "lab" outside the Lab folder is an ordinary note.
        let labNote = try await writer.createFile(in: kb, name: "lab", initialContents: "# lab\n")
        #expect(labNote.lastPathComponent == "lab.md")
        #expect(git.all.count == 4)
    }

    @MainActor
    @Test("a rename elsewhere leaves the links inside Lab pages as written, and says so")
    func renameSkipsLabLinks() async throws {
        let root = try makeVault(); defer { try? FileManager.default.removeItem(at: root) }
        let kb = root.appendingPathComponent("knowledge-base")
        let lab = kb.appendingPathComponent("lab/x/x.md")
        let service = KnowledgeBaseService(scoutDirectory: root, fileEvents: NoopFS(), drafts: KBDraftStore())
        await service.reparseAndWait()
        let plan = KBRenameLinkPlan.make(renaming: "knowledge-base/people/alex.md", index: service.index,
                                         scoutDirectory: service.scoutDirectory, drafts: service.drafts)
        #expect(plan.labPages == ["knowledge-base/lab/x/x.md"])
        #expect(plan.notes.map(\.lastPathComponent) == ["hub.md"])

        let writer = KnowledgeBaseFileWriter(scoutDirectory: root, gitService: nil)
        let result = try await writer.renameUpdatingLinks(
            fileURL: kb.appendingPathComponent("people/alex.md"), to: "alexandra", links: plan)
        #expect(result.links.skipped == [.init(path: "knowledge-base/lab/x/x.md", reason: .labPage)])
        #expect(result.links.notesUpdated == 1)
        #expect(try String(contentsOf: kb.appendingPathComponent("hub.md"), encoding: .utf8) == "Owner: [[alexandra]].\n")
        #expect(try String(contentsOf: lab, encoding: .utf8) == Self.page)

        // A plan that lists a Lab page among the notes to update (made
        // elsewhere) still never writes it.
        let forced = KBRenameLinkPlan(index: service.index, oldPath: "knowledge-base/people/alexandra.md",
                                      notes: [lab], skipped: [])
        let again = try await writer.renameUpdatingLinks(fileURL: result.url, to: "alex", links: forced)
        #expect(again.links.skipped == [.init(path: "knowledge-base/lab/x/x.md", reason: .labPage)])
        #expect(try String(contentsOf: lab, encoding: .utf8) == Self.page)
    }

    @Test("what counts as the Lab")
    func labPaths() throws {
        #expect(KBLabPages.contains(relativePath: "knowledge-base/lab"))
        #expect(KBLabPages.contains(relativePath: "knowledge-base/lab/"))
        #expect(KBLabPages.contains(relativePath: "knowledge-base/lab/x/x.md"))
        #expect(KBLabPages.contains(relativePath: "knowledge-base/lab/x/experiments/e1/e1.md"))
        #expect(KBLabPages.contains(relativePath: "Knowledge-Base/LAB/x/x.md"))
        #expect(!KBLabPages.contains(relativePath: "knowledge-base/lab.md"))
        #expect(!KBLabPages.contains(relativePath: "knowledge-base/laboratory/x.md"))
        #expect(!KBLabPages.contains(relativePath: "knowledge-base/people/lab/x.md"))
        #expect(!KBLabPages.contains(relativePath: "knowledge-base"))

        let scout = URL(fileURLWithPath: "/vault")
        #expect(KBLabPages.contains(URL(fileURLWithPath: "/vault/knowledge-base/lab/x/x.md"), scoutDirectory: scout))
        #expect(!KBLabPages.contains(URL(fileURLWithPath: "/vault/knowledge-base/people/alex.md"), scoutDirectory: scout))
        #expect(!KBLabPages.contains(URL(fileURLWithPath: "/elsewhere/knowledge-base/lab/x.md"), scoutDirectory: scout))
        #expect(KBLabPages.looksLikeLabPath(URL(fileURLWithPath: "/vault/knowledge-base/lab/x/x.md")))
        #expect(!KBLabPages.looksLikeLabPath(URL(fileURLWithPath: "/vault/knowledge-base/people/lab.md")))
    }

    @Test("a note that is a symlink into the Lab is a Lab page too")
    func symlinkIntoLab() async throws {
        let root = try makeVault(); defer { try? FileManager.default.removeItem(at: root) }
        let kb = root.appendingPathComponent("knowledge-base")
        let link = kb.appendingPathComponent("shortcut.md")
        try FileManager.default.createSymbolicLink(at: link, withDestinationURL: kb.appendingPathComponent("lab/x/x.md"))
        let writer = KnowledgeBaseFileWriter(scoutDirectory: root, gitService: nil)
        await #expect(throws: KBWriterError.self) {
            try await writer.save(fileURL: link, contents: "gone\n", baselineContents: Self.page, label: "shortcut")
        }
        #expect(try String(contentsOf: kb.appendingPathComponent("lab/x/x.md"), encoding: .utf8) == Self.page)
    }

    @Test("the refusal reads as a plain problem")
    func problemWording() {
        let problem = WriteProblem.from(KBWriterError.labPage("x.md"), action: "change the note")
        #expect(problem.title == "Couldn't change the note")
        #expect(problem.message == "x.md is in the Lab. Lab pages are changed from the Lab tab.")
        #expect(!problem.retryable)
    }
}

@MainActor
@Suite("KB — Lab pages in the editor")
struct KBLabReadOnlyEditorTests {

    @Test("no draft is kept for a Lab page")
    func noLabDrafts() {
        let store = KBDraftStore()
        let lab = URL(fileURLWithPath: "/vault/knowledge-base/lab/x/x.md")
        let alex = URL(fileURLWithPath: "/vault/knowledge-base/people/alex.md")
        let dirty = KBDraft(text: "edited", originalText: "original", baselineContents: "original", baselineDate: nil)
        store.update(dirty, for: lab)
        store.update(dirty, for: alex)
        #expect(store.draft(for: lab) == nil)
        #expect(store.draft(for: alex) == dirty)
        #expect(store.unsavedFileNames == ["alex.md"])
    }

    @Test("a Lab page opens read-only with the notice; other notes keep every control")
    func access() {
        typealias A = KBEditorView.Access
        let lab = A.for(relativePath: "knowledge-base/lab/x/x.md", isMarkdown: true)
        #expect(lab == A(canEdit: false, showsLabNotice: true, modes: [.read]))
        #expect(A.for(relativePath: "knowledge-base/lab/x/meta.yaml", isMarkdown: false)
                == A(canEdit: false, showsLabNotice: true, modes: [.source]))
        #expect(A.for(relativePath: "knowledge-base/people/alex.md", isMarkdown: true)
                == A(canEdit: true, showsLabNotice: false, modes: [.read, .rich, .source]))
        #expect(KBLabPages.notice == "Lab pages are changed from the Lab tab.")
    }

    @Test("the reader drops every change a read-only page asks for")
    func readerDropsChanges() {
        typealias R = KBReaderWebView
        for type in ["edit", "editDone", "editDiscard", "comment", "retract", "toggleTask"] {
            #expect(!R.accepts(type, version: 3, current: 3, editable: false), "\(type)")
            #expect(R.accepts(type, version: 3, current: 3, editable: true), "\(type)")
            #expect(!R.accepts(type, version: 2, current: 3, editable: true), "\(type)")
        }
        // Reading and following links still work.
        for type in ["ready", "openWiki", "openTag", "openURL"] {
            #expect(R.accepts(type, version: nil, current: 3, editable: false), "\(type)")
        }
    }

    @Test("the Lab notice never makes the note column taller than offered")
    func labBannerFits() {
        let column = KBNoteColumnLayout {
            VStack(spacing: 0) {
                Text("header").lineLimit(1)
                KBEditorView.labPageBanner(openLab: {})
                Color.clear
            }
        }
        #expect(LayoutHarness.size(of: column, proposing: .zero).height == 0)
        let width = Double(KnowledgeBaseView.minEditorWidth)
        let real = LayoutHarness.size(of: column, proposing: CGSize(width: width, height: 600))
        #expect(real.height == 600)
        #expect(real.width <= width + 0.5, "the column asked for \(real.width) pt at \(width) pt wide")
    }

    @Test("the rename sheet and its result say Lab pages keep the old name")
    func renameWording() {
        typealias Links = KBEditorView.RenameLinks
        let links = Links.make(inbound: [.init(path: "knowledge-base/hub.md", links: 2),
                                         .init(path: "knowledge-base/lab/x/x.md", links: 1)],
                               unsavedPaths: [])
        #expect(links == Links(links: 3, notes: 2, unsaved: 0, lab: 1))
        #expect(links.labNote == "1 Lab page links here and won't be updated. Lab pages are changed from the Lab tab.")
        #expect(Links(links: 1, notes: 1, unsaved: 0).labNote == nil)

        let onlyLab = Links.outcomeNotice(
            KBRenameLinkReport(linksUpdated: 2, notesUpdated: 1,
                               skipped: [.init(path: "knowledge-base/lab/x/x.md", reason: .labPage)]),
            commitProblem: nil)
        #expect(onlyLab?.message == "Not updated: x (a Lab page). Its links still use the old name. "
                + "Lab pages are changed from the Lab tab.")
        let mixed = Links.outcomeNotice(
            KBRenameLinkReport(skipped: [.init(path: "knowledge-base/hub.md", reason: .unsavedEdits),
                                         .init(path: "knowledge-base/lab/x/x.md", reason: .labPage)]),
            commitProblem: nil)
        #expect(mixed?.message.hasSuffix("fix them by hand, or undo the rename. Lab pages are changed from the Lab tab.") == true)
    }

    @Test("the New note sheet doesn't offer the Lab's folders")
    func newNoteFolders() {
        let kb = URL(fileURLWithPath: "/vault/knowledge-base")
        func dir(_ rel: String, _ children: [KBNode]) -> KBNode {
            KBNode(kind: .directory, url: URL(fileURLWithPath: "/vault/\(rel)"), relativePath: rel,
                   name: (rel as NSString).lastPathComponent, ext: "", children: children)
        }
        func file(_ rel: String) -> KBNode {
            KBNode(kind: .file, url: URL(fileURLWithPath: "/vault/\(rel)"), relativePath: rel,
                   name: (rel as NSString).lastPathComponent, ext: "md", children: [])
        }
        let tree = [dir("knowledge-base/lab", [dir("knowledge-base/lab/x", [file("knowledge-base/lab/x/x.md")])]),
                    dir("knowledge-base/people", [file("knowledge-base/people/alex.md")])]
        #expect(KnowledgeBaseView.directories(in: tree, kbRoot: kb).map(\.label) == ["knowledge-base", "knowledge-base/people"])
    }
}
