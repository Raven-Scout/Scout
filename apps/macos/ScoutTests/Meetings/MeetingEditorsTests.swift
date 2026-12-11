import Foundation
import Testing
@testable import Scout

/// One meeting file editor per meeting page on the stack, held outside the page view (`MeetingEditors`): a page
/// pushed over it and gone back from finds the same editor with its unsaved text; a page that leaves the stack
/// has its text saved, then its editor dropped. Temporary vaults only.
@MainActor
@Suite("Meeting editors")
struct MeetingEditorsTests {
    private static let relativePath = "knowledge-base/work/meetings/platform-standup/2026-12-08.md"
    private static let ref = MeetingRef(target: relativePath, name: "Platform standup", time: "09:30", status: nil)

    /// A temporary vault with the template meeting file. Never the real vault.
    private struct Vault {
        let root: URL
        let url: URL
        init() throws {
            root = FileManager.default.temporaryDirectory
                .appendingPathComponent("meeting-editors-\(UUID().uuidString)").resolvingSymlinksInPath()
            url = root.appendingPathComponent(MeetingEditorsTests.relativePath)
            try FileManager.default.createDirectory(at: url.deletingLastPathComponent(),
                                                    withIntermediateDirectories: true)
            try Data(MeetingFileTests.template.utf8).write(to: url)
        }
        func disk() -> String { (try? String(contentsOf: url, encoding: .utf8)) ?? "" }
        func tearDown() { try? FileManager.default.removeItem(at: root) }
    }

    /// The page's editor, made as the page makes it: loaded, with an idle wait no test reaches.
    private func editor(_ editors: MeetingEditors, page: Int, _ vault: Vault) -> MeetingFileEditor {
        editors.editor(for: page, fileURL: vault.url) {
            let made = MeetingFileEditor(fileURL: vault.url, label: "platform-standup/2026-12-08",
                                         writer: KnowledgeBaseFileWriter(scoutDirectory: vault.root, gitService: nil),
                                         drafts: KBDraftStore(), idle: .seconds(3600))
            made.load()
            return made
        }
    }

    /// The meeting's page on top of a stack, its editor holding "Sam needs two more days." unsaved.
    private func typedOnTop(_ editors: MeetingEditors, _ vault: Vault) throws
        -> (BriefingStack, MeetingFileEditor, Int) {
        var stack = BriefingStack()
        stack.push(.meeting(Self.ref))
        let page = try #require(stack.topID)
        let made = editor(editors, page: page, vault)
        #expect(made.beginNotesEdit())
        #expect(made.type("Sam needs two more days."))
        #expect(made.isDirty)
        return (stack, made, page)
    }

    @Test func aPagePushedOverAndBackKeepsTheEditorAndItsText() async throws {
        let vault = try Vault(); defer { vault.tearDown() }
        let editors = MeetingEditors()
        var (stack, typed, page) = try typedOnTop(editors, vault)
        stack.push(.note("people/priya"))
        await editors.keep(pages: stack.pageIDs).value
        stack.back()
        await editors.keep(pages: stack.pageIDs).value
        #expect(stack.topID == page)
        let back = try #require(editors.editor(for: page))
        #expect(back === typed)
        #expect(back.isDirty)
        #expect(back.text.contains("Sam needs two more days."))
        // Asking again for the same file gives the kept editor, not a new one that reads the disk.
        #expect(editor(editors, page: page, vault) === typed)
    }

    @Test func aPageLeavingTheStackIsSavedThenDropped() async throws {
        let vault = try Vault(); defer { vault.tearDown() }
        let editors = MeetingEditors()
        var (stack, typed, page) = try typedOnTop(editors, vault)
        stack.back()
        await editors.keep(pages: stack.pageIDs).value
        #expect(MeetingFile(text: vault.disk()).notes == "Sam needs two more days.")
        #expect(!typed.isDirty)
        #expect(editors.editor(for: page) == nil)
    }

    @Test func aHomeRequestSavesADirtyEditor() async throws {
        let vault = try Vault(); defer { vault.tearDown() }
        let editors = MeetingEditors()
        var (stack, _, page) = try typedOnTop(editors, vault)
        stack.push(.note("people/priya"))
        stack.popToList()
        await editors.keep(pages: stack.pageIDs).value
        #expect(MeetingFile(text: vault.disk()).notes == "Sam needs two more days.")
        #expect(editors.editor(for: page) == nil)
    }

    @Test func anEditorForAnotherFileIsSavedBeforeItIsReplaced() async throws {
        let vault = try Vault(); defer { vault.tearDown() }
        let other = try Vault(); defer { other.tearDown() }
        let editors = MeetingEditors()
        let (_, typed, page) = try typedOnTop(editors, vault)
        let replaced = editor(editors, page: page, other)
        #expect(replaced !== typed)
        await editors.settled()
        #expect(MeetingFile(text: vault.disk()).notes == "Sam needs two more days.")
    }
}
