import Foundation
import Testing
@testable import Scout

/// The page stack's bookkeeping shared by the Daily Briefing and the Meetings page (`BriefingStackPages`): when
/// the view holding the stack goes for good (a sidebar switch), its meeting pages' editors are let go of as when
/// their pages leave the stack, the text saved and a save that fails told. Temporary vaults only.
@MainActor
@Suite("Briefing stack pages")
struct BriefingStackPagesTests {
    private static let relativePath = "knowledge-base/work/meetings/platform-standup/2026-12-08.md"
    private static let ref = MeetingRef(target: relativePath, name: "Platform standup", time: "09:30", status: nil)

    /// A temporary vault with the template meeting file. Never the real vault.
    private struct Vault {
        let root: URL
        let url: URL
        init() throws {
            root = FileManager.default.temporaryDirectory
                .appendingPathComponent("briefing-stack-pages-\(UUID().uuidString)").resolvingSymlinksInPath()
            url = root.appendingPathComponent(BriefingStackPagesTests.relativePath)
            try FileManager.default.createDirectory(at: url.deletingLastPathComponent(),
                                                    withIntermediateDirectories: true)
            try Data(MeetingFileTests.template.utf8).write(to: url)
        }
        func disk() -> String { (try? String(contentsOf: url, encoding: .utf8)) ?? "" }
        func tearDown() { try? FileManager.default.removeItem(at: root) }
    }

    /// The meeting's page on top of a stack, its editor holding "Sam needs two more days." unsaved.
    private func typedOnTop(_ editors: MeetingEditors, _ vault: Vault) throws -> (MeetingFileEditor, Int) {
        var stack = BriefingStack()
        stack.push(.meeting(Self.ref))
        let page = try #require(stack.topID)
        let made = editors.editor(for: page, fileURL: vault.url) {
            let made = MeetingFileEditor(fileURL: vault.url, label: "platform-standup/2026-12-08",
                                         writer: KnowledgeBaseFileWriter(scoutDirectory: vault.root, gitService: nil),
                                         drafts: KBDraftStore(), idle: .seconds(3600))
            made.load()
            return made
        }
        #expect(made.beginNotesEdit())
        #expect(made.type("Sam needs two more days."))
        #expect(made.isDirty)
        return (made, page)
    }

    @Test func theStackGoneSavesItsMeetingPagesAndLetsThemGo() async throws {
        let vault = try Vault(); defer { vault.tearDown() }
        let editors = MeetingEditors()
        let feedback = VaultUndoController()
        editors.problems = feedback
        let (typed, page) = try typedOnTop(editors, vault)
        await BriefingStackPages.stackGone(editors: editors).value
        #expect(MeetingFile(text: vault.disk()).notes == "Sam needs two more days.")
        #expect(!typed.isDirty)
        #expect(editors.editor(for: page) == nil)
        #expect(feedback.problem == nil)
    }

    @Test func aSaveThatFailsAsTheStackGoesIsReported() async throws {
        let vault = try Vault(); defer { vault.tearDown() }
        let editors = MeetingEditors()
        let feedback = VaultUndoController()
        editors.problems = feedback
        let (typed, _) = try typedOnTop(editors, vault)
        // A run rewrites the file under the unsaved text.
        try Data((MeetingFileTests.template + "\nA run's line.\n").utf8).write(to: vault.url)
        try FileManager.default.setAttributes([.modificationDate: Date(timeIntervalSinceNow: 60)],
                                              ofItemAtPath: vault.url.path)
        await BriefingStackPages.stackGone(editors: editors).value
        #expect(typed.isDirty)
        let problem = try #require(feedback.problem)
        #expect(problem.title.hasSuffix("were not saved"))
    }
}
