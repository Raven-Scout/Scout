import Foundation
import SwiftUI
import Testing
@testable import Scout

/// Lab pages (`knowledge-base/lab/`) are read-only in the Knowledge Base: the
/// Lab tab changes them, through the engine. The writer refuses every change
/// to one before touching it, and the reader shows a notice instead of taking
/// comments or fixes (`KBLabPages`).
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

    @Test("an edit of a Lab page is refused, and its bytes stay as they were")
    func labPageRefused() async throws {
        let root = try makeVault(); defer { try? FileManager.default.removeItem(at: root) }
        let lab = root.appendingPathComponent("knowledge-base/lab/x/x.md")
        let before = try bytes(lab)
        let git = Commits()
        let writer = KnowledgeBaseFileWriter(scoutDirectory: root, gitService: git)

        await #expect(throws: KBWriterError.labPage("x.md")) {
            try await writer.save(fileURL: lab, contents: "# Thread x\n", baselineContents: Self.page, label: "x")
        }
        #expect(try bytes(lab) == before)
        #expect(git.all.isEmpty)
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

    @Test("a page outside the Lab is still saved")
    func otherPagesStillEditable() async throws {
        let root = try makeVault(); defer { try? FileManager.default.removeItem(at: root) }
        let kb = root.appendingPathComponent("knowledge-base")
        let alex = kb.appendingPathComponent("people/alex.md")
        let git = Commits()
        let writer = KnowledgeBaseFileWriter(scoutDirectory: root, gitService: git)

        try await writer.save(fileURL: alex, contents: "# Alex\n\nLeads the team.\n", baselineContents: "# Alex\n", label: "alex")
        #expect(try String(contentsOf: alex, encoding: .utf8) == "# Alex\n\nLeads the team.\n")
        // A note named "lab" outside the Lab folder is an ordinary note.
        let labNote = kb.appendingPathComponent("lab.md")
        try "# lab\n".write(to: labNote, atomically: true, encoding: .utf8)
        try await writer.save(fileURL: labNote, contents: "# lab\n\nNotes.\n", baselineContents: "# lab\n", label: "lab")
        #expect(git.all.count == 2)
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
        // `..` collapses before the test.
        #expect(KBLabPages.contains(URL(fileURLWithPath: "/vault/knowledge-base/people/../lab/x/x.md"), scoutDirectory: scout))
        #expect(!KBLabPages.contains(URL(fileURLWithPath: "/vault/knowledge-base/lab/../people/alex.md"), scoutDirectory: scout))
        // Siblings that start with "lab" aren't the Lab, nor is a nested copy's.
        for rel in ["knowledge-base/labs/x.md", "knowledge-base/lab-notes/x.md",
                    "knowledge-base/archive/knowledge-base/lab/old.md"] {
            #expect(!KBLabPages.contains(URL(fileURLWithPath: "/vault/\(rel)"), scoutDirectory: scout), "\(rel)")
        }
        // What holds the Lab: the knowledge base (and the Scout folder), nothing else.
        #expect(KBLabPages.holds(relativePath: "knowledge-base"))
        #expect(KBLabPages.holds(relativePath: "knowledge-base/"))
        #expect(KBLabPages.holds(relativePath: ""))
        #expect(!KBLabPages.holds(relativePath: "knowledge-base/lab"))
        #expect(!KBLabPages.holds(relativePath: "knowledge-base/people"))
        #expect(!KBLabPages.holds(relativePath: "knowledge-base/la"))
        #expect(KBLabPages.holds(URL(fileURLWithPath: "/vault/knowledge-base"), scoutDirectory: scout))
        #expect(!KBLabPages.holds(URL(fileURLWithPath: "/vault/knowledge-base/people"), scoutDirectory: scout))
    }

    @Test("a note that is a symlink into the Lab is a Lab page too")
    func symlinkIntoLab() async throws {
        let root = try makeVault(); defer { try? FileManager.default.removeItem(at: root) }
        let kb = root.appendingPathComponent("knowledge-base")
        let link = kb.appendingPathComponent("shortcut.md")
        try FileManager.default.createSymbolicLink(at: link, withDestinationURL: kb.appendingPathComponent("lab/x/x.md"))
        let writer = KnowledgeBaseFileWriter(scoutDirectory: root, gitService: nil)
        await #expect(throws: KBWriterError.labPage("shortcut.md")) {
            try await writer.save(fileURL: link, contents: "gone\n", baselineContents: Self.page, label: "shortcut")
        }
        #expect(try String(contentsOf: kb.appendingPathComponent("lab/x/x.md"), encoding: .utf8) == Self.page)
    }

    @Test("a note in a folder symlinked into the Lab, or reached through `..`, is a Lab page")
    func folderSymlinkAndDotDot() async throws {
        let root = try makeVault(); defer { try? FileManager.default.removeItem(at: root) }
        let kb = root.appendingPathComponent("knowledge-base")
        let alias = kb.appendingPathComponent("alias")
        try FileManager.default.createSymbolicLink(at: alias, withDestinationURL: kb.appendingPathComponent("lab/x"))
        let writer = KnowledgeBaseFileWriter(scoutDirectory: root, gitService: nil)
        await #expect(throws: KBWriterError.labPage("x.md")) {
            try await writer.save(fileURL: alias.appendingPathComponent("x.md"), contents: "gone\n",
                                  baselineContents: Self.page, label: "x")
        }
        await #expect(throws: KBWriterError.labPage("x.md")) {
            try await writer.save(fileURL: kb.appendingPathComponent("people/../lab/x/x.md"), contents: "gone\n",
                                  baselineContents: Self.page, label: "x")
        }
        #expect(try String(contentsOf: kb.appendingPathComponent("lab/x/x.md"), encoding: .utf8) == Self.page)
    }

    @Test("folders named like the Lab, and a nested copy's lab folder, stay editable")
    func lookalikesEditable() async throws {
        let root = try makeVault(); defer { try? FileManager.default.removeItem(at: root) }
        let kb = root.appendingPathComponent("knowledge-base")
        let writer = KnowledgeBaseFileWriter(scoutDirectory: root, gitService: nil)
        for rel in ["labs", "lab-notes", "archive/knowledge-base/lab"] {
            let folder = kb.appendingPathComponent(rel)
            try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
            let note = folder.appendingPathComponent("n.md")
            try "a\n".write(to: note, atomically: true, encoding: .utf8)
            try await writer.save(fileURL: note, contents: "b\n", baselineContents: "a\n", label: "n")
            #expect(try String(contentsOf: note, encoding: .utf8) == "b\n", "\(rel)")
        }
    }

    @Test("the refusal reads as a plain problem")
    func problemWording() {
        let problem = WriteProblem.from(KBWriterError.labPage("x.md"), action: "change the note")
        #expect(problem.title == "Couldn't change the note")
        #expect(problem.message == "x.md is in the Lab. Lab pages are read-only. To ask for a change, comment on the thread in the Lab.")
        #expect(!problem.retryable)
    }
}

@MainActor
@Suite("KB — Lab pages in the editor")
struct KBLabReadOnlyEditorTests {

    /// Review N2/N3: the editor asks    /// Review N2/N3: the editor asks the writer's own question, so a note
    /// shown editable saves, and one that wouldn't save shows read-only.
    @Test("the editor's Lab test is the writer's: a symlink into the Lab reads as a Lab page, a nested copy doesn't")
    func editorMatchesWriter() async throws {
        let root = FileManager.default.temporaryDirectory
            .appendingPathComponent("kb-lab-editor-\(UUID().uuidString)").resolvingSymlinksInPath()
        defer { try? FileManager.default.removeItem(at: root) }
        let kb = root.appendingPathComponent("knowledge-base")
        let nestedDir = kb.appendingPathComponent("archive/knowledge-base/lab")
        try FileManager.default.createDirectory(at: kb.appendingPathComponent("lab/x"), withIntermediateDirectories: true)
        try FileManager.default.createDirectory(at: nestedDir, withIntermediateDirectories: true)
        try "# x\n".write(to: kb.appendingPathComponent("lab/x/x.md"), atomically: true, encoding: .utf8)
        try "# old\n".write(to: nestedDir.appendingPathComponent("old.md"), atomically: true, encoding: .utf8)
        let shortcut = kb.appendingPathComponent("shortcut.md")
        try FileManager.default.createSymbolicLink(at: shortcut, withDestinationURL: kb.appendingPathComponent("lab/x/x.md"))

        let service = KnowledgeBaseService(scoutDirectory: root, fileEvents: NoopFS())
        await service.reparseAndWait()
        let writer = KnowledgeBaseFileWriter(scoutDirectory: root, gitService: nil)

        #expect(service.isLabPage(shortcut))
        #expect(KBEditorView.Access.for(isLabPage: service.isLabPage(shortcut), isMarkdown: true).canEdit == false)

        let nested = nestedDir.appendingPathComponent("old.md")
        #expect(!service.isLabPage(nested))
        #expect(KBEditorView.Access.for(isLabPage: service.isLabPage(nested), isMarkdown: true).canEdit)
        try await writer.save(fileURL: nested, contents: "edited", baselineContents: "# old\n", label: "old")
        #expect(try String(contentsOf: nested, encoding: .utf8) == "edited")
    }

    @Test("a Lab page opens read-only with the notice; other notes take comments and fixes")
    func access() {
        typealias A = KBEditorView.Access
        #expect(A.for(isLabPage: true, isMarkdown: true) == A(canEdit: false, showsLabNotice: true))
        #expect(A.for(isLabPage: true, isMarkdown: false) == A(canEdit: false, showsLabNotice: true))
        #expect(A.for(isLabPage: false, isMarkdown: true) == A(canEdit: true, showsLabNotice: false))
        // A file that isn't a note is shown as text, read-only.
        #expect(A.for(isLabPage: false, isMarkdown: false) == A(canEdit: false, showsLabNotice: false))
        #expect(KBLabPages.notice == "Lab pages are read-only. To ask for a change, comment on the thread in the Lab.")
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
                KBEditorView.labPageHint(openLab: {})
                Color.clear
            }
        }
        #expect(LayoutHarness.size(of: column, proposing: .zero).height == 0)
        let width = Double(KnowledgeBaseView.minEditorWidth)
        let real = LayoutHarness.size(of: column, proposing: CGSize(width: width, height: 600))
        #expect(real.height == 600)
        #expect(real.width <= width + 0.5, "the column asked for \(real.width) pt at \(width) pt wide")
    }
}
