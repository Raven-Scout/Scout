import Foundation
import Testing
@testable import Scout

/// An action item page follows its action item across rewrites of the day file: task ids encode a row's
/// position, so the page keeps a key (tag, else subject and place) and finds the action item again on
/// every reparse.
@Suite("Action item key")
struct ActionItemKeyTests {
    private static let sourceURL = URL(fileURLWithPath: "/tmp/action-items-2026-12-10.md")

    private func sections(_ body: String) throws -> [ActionSection] {
        let text = "# Action Items\n\n" + body
        return try ActionItemsParser.parse(text: text, sourceURL: Self.sourceURL, sourceBytes: text.utf8.count)
            .sections
    }

    private func task(_ subject: String, in sections: [ActionSection], nth: Int = 0) throws -> ActionTask {
        let all = sections.flatMap { $0.tasks + $0.collapsed.flatMap(\.tasks) }
            .filter { $0.plainSubject.contains(subject) }
        return try #require(all.count > nth ? all[nth] : nil, "no \(subject) #\(nth)")
    }

    @Test func aTaggedActionItemIsFoundAfterALineIsAddedAbove() throws {
        let before = try sections("## 🔴 Urgent\n- [ ] [#XI7391] Reply to Priya\n")
        let first = try task("Reply to Priya", in: before)
        let key = ActionItemKey(first, in: before)
        let after = try sections("## 🔴 Urgent\n- [ ] [#IOTA] Book the room\n- [ ] [#XI7391] Reply to Priya\n")
        let found = try #require(key.find(in: after))
        #expect(found.task.shortPrefix == "XI7391")
        #expect(found.task.id != first.id)
        #expect(found.section.title.contains("Urgent"))
    }

    @Test func aTagMatchesWhateverItsCase() throws {
        let doc = try sections("## 🔴 Urgent\n- [ ] [#XI7391] Reply to Priya\n")
        let key = ActionItemKey(tag: "xi7391", subject: "Something else")
        #expect(key.find(in: doc)?.task.shortPrefix == "XI7391")
    }

    @Test func anUntaggedLineIsFoundBySubjectAndPlace() throws {
        let body = "## 🟡 To Do\n- [ ] Follow up with Sam\n- [ ] Follow up with Sam\n"
        let before = try sections(body)
        let second = try task("Follow up with Sam", in: before, nth: 1)
        let key = ActionItemKey(second, in: before)
        #expect(key.place == 1)
        #expect(key.tag == nil)
        let after = try sections("## 🟡 To Do\n- [ ] Book the room\n- [ ] Follow up with Sam\n- [ ] Follow up with Sam\n")
        let found = try #require(key.find(in: after))
        // The heading is line 3; the added line pushes the second namesake from line 5 to line 6.
        #expect(second.lineNumber == 5)
        #expect(found.task.lineNumber == 6)
    }

    @Test func aDoneActionItemIsStillFound() throws {
        let before = try sections("## 🔴 Urgent\n- [ ] [#XI7391] Reply to Priya\n\n## ✅ Done\n")
        let key = ActionItemKey(try task("Reply to Priya", in: before), in: before)
        let after = try sections("## 🔴 Urgent\n\n## ✅ Done\n- [x] [#XI7391] Reply to Priya\n")
        let found = try #require(key.find(in: after))
        #expect(found.task.done)
        #expect(found.section.kind == .done)
    }

    @Test func anArchivedActionItemIsFound() throws {
        let doc = try sections("""
        ## 🟡 To Do
        - [ ] Book the room

        <details><summary>Parked</summary>

        - [ ] Follow up with Sam

        </details>
        """)
        let archived = try task("Follow up with Sam", in: doc)
        #expect(doc.flatMap(\.tasks).allSatisfy { $0.id != archived.id }, "the fixture's line is not archived")
        let found = try #require(ActionItemKey(archived, in: doc).find(in: doc))
        #expect(found.task.id == archived.id)
        #expect(found.section.kind == .todo)
    }

    @Test func aGoneActionItemFindsNothing() throws {
        let before = try sections("## 🔴 Urgent\n- [ ] [#XI7391] Reply to Priya\n")
        let key = ActionItemKey(try task("Reply to Priya", in: before), in: before)
        let after = try sections("## 🔴 Urgent\n- [ ] [#IOTA] Book the room\n")
        #expect(key.find(in: after) == nil)
        let untagged = try sections("## 🟡 To Do\n- [ ] Follow up with Sam\n")
        let untaggedKey = ActionItemKey(try task("Follow up with Sam", in: untagged), in: untagged)
        #expect(untaggedKey.find(in: try sections("## 🟡 To Do\n- [ ] Book the room\n")) == nil)
    }

    @Test func thePagerCountsTheShownRows() {
        let a = UUID(), b = UUID(), c = UUID()
        #expect(BriefingPager.position(of: b, in: [a, b, c])
                == .init(index: 1, count: 3, previous: a, next: c))
        #expect(BriefingPager.position(of: a, in: [a, b, c])
                == .init(index: 0, count: 3, previous: nil, next: b))
        #expect(BriefingPager.position(of: c, in: [a, b, c])?.next == nil)
        #expect(BriefingPager.position(of: UUID(), in: [a, b, c]) == nil)
    }

    // MARK: Untagged namesakes never resolve to a neighbour (review of Task 3)

    private static let twoNamesakes = "## 🟡 To Do\n- [ ] Follow up with Sam\n- [ ] Follow up with Sam\n\n## ✅ Done\n"

    @Test func aNamesakeMovedToDoneNeverResolvesToTheOther() throws {
        let before = try sections(Self.twoNamesakes)
        let first = try task("Follow up with Sam", in: before, nth: 0)
        let key = ActionItemKey(first, in: before)
        let after = try sections("## 🟡 To Do\n- [ ] Follow up with Sam\n\n## ✅ Done\n- [x] Follow up with Sam\n")
        let found = key.find(in: after)
        #expect(found == nil, "resolved to a namesake: \(String(describing: found?.task))")
    }

    @Test func theKeyedNamesakeDeletedResolvesToNothing() throws {
        let before = try sections(Self.twoNamesakes)
        let key = ActionItemKey(try task("Follow up with Sam", in: before, nth: 1), in: before)
        #expect(key.find(in: try sections("## 🟡 To Do\n- [ ] Follow up with Sam\n\n## ✅ Done\n")) == nil)
    }

    @Test func anotherNamesakeDeletedResolvesToNothing() throws {
        let before = try sections(Self.twoNamesakes)
        let key = ActionItemKey(try task("Follow up with Sam", in: before, nth: 0), in: before)
        // The second went: the one left is at the keyed place, but the count can't tell it is the keyed one.
        #expect(key.find(in: try sections("## 🟡 To Do\n- [ ] Follow up with Sam\n\n## ✅ Done\n")) == nil)
    }

    @Test func aLineAddedAboveNamesakesChangesNothing() throws {
        let before = try sections(Self.twoNamesakes)
        let first = try task("Follow up with Sam", in: before, nth: 0)
        let key = ActionItemKey(first, in: before)
        let after = try sections("## 🟡 To Do\n- [ ] Book the room\n- [ ] Follow up with Sam\n- [ ] Follow up with Sam\n\n## ✅ Done\n")
        #expect(key.find(in: after)?.task.lineNumber == first.lineNumber + 1)
    }

    @Test func aTaggedActionItemMovedToDoneStillResolves() throws {
        let before = try sections("## 🔴 Urgent\n- [ ] [#XI7391] Follow up with Sam\n- [ ] [#IOTA] Follow up with Sam\n\n## ✅ Done\n")
        let key = ActionItemKey(try task("Follow up with Sam", in: before, nth: 0), in: before)
        let after = try sections("## 🔴 Urgent\n- [ ] [#IOTA] Follow up with Sam\n\n## ✅ Done\n- [x] [#XI7391] Follow up with Sam\n")
        let found = try #require(key.find(in: after))
        #expect(found.task.shortPrefix == "XI7391" && found.task.done)
    }

    /// After the page's own Done or Reopen: the one namesake now in the other state is the one written.
    @Test func aKeyFollowsItsOwnDone() throws {
        let before = try sections(Self.twoNamesakes)
        let key = ActionItemKey(try task("Follow up with Sam", in: before, nth: 0), in: before)
        let after = try sections("## 🟡 To Do\n- [ ] Follow up with Sam\n\n## ✅ Done\n- [x] Follow up with Sam\n")
        let next = try #require(key.toggled(in: after))
        #expect(next.find(in: after)?.task.done == true)
        // Two done namesakes: which one was written can't be told, so no key.
        let ambiguous = try sections("## 🟡 To Do\n\n## ✅ Done\n- [x] Follow up with Sam\n- [x] Follow up with Sam\n")
        #expect(key.toggled(in: ambiguous) == nil)
        let tagged = ActionItemKey(tag: "XI7391", subject: "Reply to Priya")
        #expect(tagged.toggled(in: after) == tagged)
    }

    /// A Done that did not land (failed, changed nothing, or the file was rewritten first) leaves an
    /// already-done namesake alone on the done side: it is not the keyed action item.
    @Test func aToggleThatDidNotLandFollowsNoNamesake() throws {
        let day = try sections("## 🟡 To Do\n- [ ] Follow up with Sam\n\n## ✅ Done\n- [x] Follow up with Sam\n")
        let key = ActionItemKey(try task("Follow up with Sam", in: day, nth: 0), in: day)
        try #require(key.find(in: day)?.task.done == false)
        #expect(key.toggled(in: day) == nil, "re-keyed onto the done namesake")
    }

    /// A key made while the done side already held a namesake: after its own Done lands there are two done
    /// namesakes, and which one was written can't be told, so no key (review of Task 3).
    @Test func aToggleWithANamesakeAlreadyOnTheOtherSideFollowsNothing() throws {
        let before = try sections("## 🟡 To Do\n- [ ] Follow up with Sam\n\n## ✅ Done\n- [x] Follow up with Sam\n")
        let key = ActionItemKey(try task("Follow up with Sam", in: before, nth: 0), in: before)
        try #require(key.others == 1)
        let after = try sections("## 🟡 To Do\n\n## ✅ Done\n- [x] Follow up with Sam\n- [x] Follow up with Sam\n")
        #expect(key.toggled(in: after) == nil)
    }

    /// An indented sub-line has no page of its own: its key finds nothing.
    @Test func anUntaggedSubLineFindsNothing() throws {
        let day = try sections("## 🟡 To Do\n- [ ] Plan the offsite\n  - [ ] Follow up with Sam\n")
        let sub = try task("Follow up with Sam", in: day)
        try #require(sub.indentLevel > 0)
        #expect(ActionItemKey(sub, in: day).find(in: day) == nil)
    }
}
