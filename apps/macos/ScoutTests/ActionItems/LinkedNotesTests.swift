import Testing
import Foundation
@testable import Scout

@Suite("Linked notes")
struct LinkedNotesTests {
    private func task(subject: String, body: String = "", details: [String] = [],
                      links: [TaskDeepLink] = []) -> ActionTask {
        ActionTask(
            id: UUID(), lineNumber: 1, done: false, subject: subject, plainSubject: subject,
            body: body, comments: [], deepLinks: links,
            details: details.map { TaskDetail(depth: 0, text: $0) },
            snoozedUntil: nil, carriedInFrom: nil)
    }

    @Test func linksOnTheLineComeBeforeLinksInTheNote() {
        let entries = LinkedNotes.collect(
            task: task(subject: "Reply to [[people/priya]]", details: ["see [[platform-auth|the auth note]]"]),
            contextNote: "[[people/sam]]")
        #expect(entries.map(\.name) == ["priya", "the auth note", "sam"])
        #expect(entries.map(\.place) == [.actionItem, .actionItem, .contextNote])
        #expect(entries.map(\.target) == ["people/priya", "platform-auth", "people/sam"])
    }

    /// The engine links the action item's own context note from its line; its page shows that note already,
    /// so it is no linked note. Another action item's context note is.
    @Test func theActionItemsOwnContextNoteIsLeftOut() {
        let own = ActionTask(
            id: UUID(), lineNumber: 1, done: false,
            subject: "[#XI7391] Reply to Priya → [[action-items/context/XI7391|context]]",
            plainSubject: "Reply to Priya", body: "", comments: [], deepLinks: [], details: [],
            snoozedUntil: nil, carriedInFrom: nil, shortPrefix: "XI7391")
        let entries = LinkedNotes.collect(task: own, contextNote: "See [[action-items/context/xi7391.md]] and "
                                          + "[[action-items/context/IOTA]].")
        #expect(entries.map(\.target) == ["action-items/context/IOTA"])
    }

    @Test func aNoteLinkedTwiceIsListedOnce() {
        let entries = LinkedNotes.collect(
            task: task(subject: "Read [[Platform-Auth]]"), contextNote: "Also [[platform-auth]]")
        #expect(entries.count == 1)
        #expect(entries.first?.place == .actionItem)
    }

    @Test func crossRefsAndTicketIdsAreNotNotes() {
        let entries = LinkedNotes.collect(
            task: task(subject: "See [[#IOTA]] and [[PROJ-1234]]"), contextNote: nil)
        #expect(entries.isEmpty)
    }

    @Test func aReferenceAlreadyShownIsLeftOut() {
        let entries = LinkedNotes.collect(
            task: task(subject: "Ask", details: ["Refs: [[people/priya]]"],
                       links: [.entity(path: "people/priya", label: nil)]),
            contextNote: "[[people/priya]] and [[people/sam]]")
        #expect(entries.map(\.target) == ["people/sam"])
    }

    @Test func aLinkOnlyInTheBodyIsFound() {
        let entries = LinkedNotes.collect(task: task(subject: "Ask", body: "check [[platform-auth]]"), contextNote: nil)
        #expect(entries.map(\.target) == ["platform-auth"])
        #expect(entries.first?.place == .actionItem)
    }

    @Test func targetsAndAliasesAreTrimmed() {
        let entries = LinkedNotes.collect(task: task(subject: "[[ people/sam | Sam S ]]"), contextNote: nil)
        #expect(entries.map(\.target) == ["people/sam"])
        #expect(entries.map(\.name) == ["Sam S"])
    }

    @Test func aHeadingLinkAndTheNoteItselfAreOneEntry() {
        let entries = LinkedNotes.collect(
            task: task(subject: "[[people/priya#Role]]"), contextNote: "[[people/priya]] [[people/priya.md]]")
        #expect(entries.count == 1)
        #expect(entries.first?.target == "people/priya#Role")
        #expect(entries.first?.name == "priya")
    }

    @Test func aShownReferenceMatchesOnTheNotePart() {
        let entries = LinkedNotes.collect(
            task: task(subject: "[[people/priya#Role]]", links: [.entity(path: " People/Priya ", label: nil)]),
            contextNote: nil)
        #expect(entries.isEmpty)
    }

    @Test func embedsAndFilesAreNotNotes() {
        let entries = LinkedNotes.collect(
            task: task(subject: "![[Platform-auth]] [[diagram.png]] [[spec.pdf]] [[Notes.md]]"), contextNote: nil)
        #expect(entries.map(\.target) == ["Notes.md"])
    }

    @Test func aFolderLinkKeepsItsFolderInTheTarget() {
        let entries = LinkedNotes.collect(task: task(subject: "[[folder/Note]]"), contextNote: nil)
        #expect(entries.map(\.target) == ["folder/Note"])
        #expect(entries.map(\.name) == ["Note"])
    }

    @Test func aHeadingOnlyTargetIsNotANote() {
        #expect(LinkedNotes.collect(task: task(subject: "[[#Role]]"), contextNote: nil).isEmpty)
    }

    @Test func aDotInANameIsStillANote() {
        let entries = LinkedNotes.collect(
            task: task(subject: "[[people/j.novak]] [[v1.2]] [[v1.2 release notes]] [[node.js]] [[Q3.2026]]"),
            contextNote: nil)
        #expect(entries.map(\.target) == ["people/j.novak", "v1.2", "v1.2 release notes", "node.js", "Q3.2026"])
    }

    @Test func attachmentsAreNotNotesWhateverTheCase() {
        let entries = LinkedNotes.collect(task: task(subject: "[[diagram.png]] [[Report.PDF]] [[board.canvas]]"),
                                          contextNote: nil)
        #expect(entries.isEmpty)
    }

    @Test func aTicketWithAHeadingIsNotANote() {
        #expect(LinkedNotes.collect(task: task(subject: "[[PROJ-1234#x]] [[PROJ-1234.md]]"), contextNote: nil).isEmpty)
    }

    @Test func aLinkInsideACodeSpanIsKept() {
        let entries = LinkedNotes.collect(task: task(subject: "Use `[[platform-auth]]`"), contextNote: nil)
        #expect(entries.map(\.target) == ["platform-auth"])
    }
    @Test func liftedNoteAppearsOnce() {
        let original = ActionTask(
            id: UUID(), lineNumber: 1, done: false, subject: "Ask Priya", plainSubject: "Ask Priya",
            body: "Ask Priya. · -> [[people/priya|Priya]]", comments: [], deepLinks: [], details: [],
            snoozedUntil: nil, carriedInFrom: nil, shortPrefix: "IOTA")
        #expect(ActionItemSummary.parse(original.body).lede == "Ask Priya.")
        #expect(LinkedNotes.collect(task: original, contextNote: "[[people/priya]] [[action-items/context/IOTA]]")
            .map(\.target) == ["people/priya"])
        let entity = task(subject: "Ask", body: original.body, links: [.entity(path: "people/priya", label: nil)])
        #expect(LinkedNotes.collect(task: entity, contextNote: nil).isEmpty)
        #expect(original.body == "Ask Priya. · -> [[people/priya|Priya]]")
    }

}
