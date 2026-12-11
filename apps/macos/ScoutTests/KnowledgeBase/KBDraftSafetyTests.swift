import SwiftUI
import Testing
import Foundation
@testable import Scout

/// Pins the C1 KB note fixes: Esc on the conflict alert keeps an open edit,
/// Reload asks before discarding one, and an unreadable file is never shown
/// as an empty document. (The draft store these once covered is gone: a fix
/// saves itself as it is finished.)
@Suite("KB edit safety (C1)")
@MainActor
struct KBDraftSafetyTests {
    // MARK: - Opening a file

    @Test("a file that exists but can't be read is unreadable, not an empty document")
    func unreadableIsNotEmpty() {
        #expect(KBEditorView.resolveLoad(
            diskText: nil, fileExists: true, diskDate: nil) == .unreadable)
    }

    @Test("a missing file opens empty, with a nil baseline")
    func missingOpensEmpty() {
        #expect(KBEditorView.resolveLoad(
            diskText: nil, fileExists: false, diskDate: nil) == .loaded(text: nil, date: nil))
    }

    @Test("a readable file opens with its text and its date on disk")
    func readableOpens() {
        let date = Date(timeIntervalSince1970: 5)
        #expect(KBEditorView.resolveLoad(diskText: "disk", fileExists: true, diskDate: date)
            == .loaded(text: "disk", date: date))
    }

    // MARK: - Conflict alert

    @Test("Esc on the conflict alert keeps the edits")
    func conflictCancelKeepsEdits() {
        let cancel = KBEditorView.ConflictChoice.allCases.filter { $0.role == .cancel }
        #expect(cancel == [.keepEditing])
        #expect(KBEditorView.ConflictChoice.reload.role != .cancel)
        #expect(KBEditorView.ConflictChoice.reload.title.contains("Discard"))
    }

    // MARK: - Reload (R2)

    @Test("Reload asks before discarding unsaved edits, and reloads at once without any")
    func reloadAsksWhenDirty() {
        #expect(KBEditorView.ReloadStep.forReload(isDirty: true) == .confirmDiscard)
        #expect(KBEditorView.ReloadStep.forReload(isDirty: false) == .reloadNow)
    }

    /// What the Reload buttons call: a dirty draft only asks, it never
    /// reloads (discards) on the way.
    @Test("requestReload never reloads a dirty draft; it only asks")
    func requestReloadDispatch() {
        for isDirty in [true, false] {
            var reloaded = 0, asked = 0
            KBEditorView.requestReload(isDirty: isDirty, reload: { reloaded += 1 }, askToDiscard: { asked += 1 })
            #expect(reloaded == (isDirty ? 0 : 1), "isDirty \(isDirty)")
            #expect(asked == (isDirty ? 1 : 0), "isDirty \(isDirty)")
        }
    }

    @Test("Esc on the Reload prompt keeps the edits")
    func reloadCancelKeepsEdits() {
        let cancel = KBEditorView.ReloadChoice.allCases.filter { $0.role == .cancel }
        #expect(cancel == [.keepEditing])
        #expect(KBEditorView.ReloadChoice.discardAndReload.role == .destructive)
        #expect(KBEditorView.ReloadChoice.discardAndReload.title.contains("Discard"))
    }

    // MARK: - Inline edits, quitting

    @Test("the inline editor's confirm button doesn't claim to save the file")
    func inlineConfirmIsDone() {
        #expect(KBInlineEdit.commitTitle == "Done")
    }

    @Test("the quit prompt names the notes with unsaved edits")
    func quitPromptNamesNotes() {
        #expect(AppDelegate.unsavedDraftsMessage(["alex.md"])
            == "1 knowledge-base note has unsaved edits (alex.md). Quitting discards them.")
        let many = (1...7).map { "n\($0).md" }
        let text = AppDelegate.unsavedDraftsMessage(many)
        #expect(text.hasPrefix("7 knowledge-base notes have unsaved edits"))
        #expect(text.contains("and 2 more"))
    }
}
