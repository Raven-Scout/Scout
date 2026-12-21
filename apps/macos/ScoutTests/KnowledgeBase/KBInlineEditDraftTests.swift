import Testing
import Foundation
@testable import Scout

/// Pins the C1 review follow-ups: the reader's inline edits change the note
/// from the first keystroke, touch only what was edited, and end when the
/// note changes under them. (The rename and draft-store cases went with the
/// rename and the draft store.)
@Suite("KB inline edits (C1)")
@MainActor
struct KBInlineEditDraftTests {

    // MARK: - Inline edits

    private let note = """
    # Alex

    First paragraph.

    | Name | Role |
    | --- | --- |
    | Alex | Lead |
    """

    @Test("opening an inline editor without typing leaves the note byte-identical")
    func untouchedInlineEdit_isClean() {
        let edit = KBInlineEdit(
            target: .block(lineStart: 2, lineEnd: 2), snapshot: note,
            original: "First paragraph.", buffer: "First paragraph.")
        #expect(edit.applied == note)
        #expect(edit.owns(note))
    }

    @Test("typing in a block puts the change in the draft right away")
    func blockEdit_writesThrough() {
        var edit = KBInlineEdit(
            target: .block(lineStart: 2, lineEnd: 2), snapshot: note,
            original: "First paragraph.", buffer: "First paragraph.")
        edit.buffer = "First paragraph, edited."
        #expect(edit.applied.contains("First paragraph, edited."))
        #expect(!edit.applied.contains("First paragraph.\n"))
        // Every other line is untouched.
        #expect(edit.applied.hasPrefix("# Alex\n\n"))
        #expect(edit.applied.hasSuffix("| Alex | Lead |"))
    }

    @Test("typing in a table cell rewrites only that cell in the draft")
    func cellEdit_writesThrough() {
        var edit = KBInlineEdit(
            target: .cell(sourceLine: 6, col: 1), snapshot: note,
            original: "Lead", buffer: "Lead")
        edit.buffer = "Owner"
        let lines = edit.applied.components(separatedBy: "\n")
        #expect(lines[6] == "| Alex | Owner |")
        #expect(Array(lines[0..<6]) == Array(note.components(separatedBy: "\n")[0..<6]))
    }

    @Test("a draft the edit didn't produce (Reload, another note) ends the edit")
    func foreignSourceEndsEdit() {
        var edit = KBInlineEdit(
            target: .block(lineStart: 2, lineEnd: 2), snapshot: note,
            original: "First paragraph.", buffer: "First paragraph.")
        edit.buffer = "Typed."
        #expect(edit.owns(edit.applied))
        #expect(!edit.owns(note))            // reloaded from disk
        #expect(!edit.owns("# Priya\n"))     // a different note
    }

    @Test("Send to Scout waits while an inline edit is open")
    func commentSendWaitsForInlineEdit() {
        // Its marker goes in by line number from the edit's snapshot, and
        // sending saves the note with the unfinished edit in it.
        #expect(!KBInlineEdit.canSendComment("Check this", inlineEditOpen: true))
        #expect(KBInlineEdit.canSendComment("Check this", inlineEditOpen: false))
        #expect(!KBInlineEdit.canSendComment("   ", inlineEditOpen: false))
    }

    @Test("the inline editor's buttons say what they do")
    func inlineButtonTitles() {
        #expect(KBInlineEdit.commitTitle == "Done")
        #expect(KBInlineEdit.discardTitle == "Discard")
    }
}
