import Testing
import Foundation
@testable import Scout

@Suite("Linked notes")
struct LinkedNotesTests {
    private func task(subject: String, details: [String] = [], links: [TaskDeepLink] = []) -> ActionTask {
        ActionTask(
            id: UUID(), lineNumber: 1, done: false, subject: subject, plainSubject: subject,
            body: "", comments: [], deepLinks: links,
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
}
