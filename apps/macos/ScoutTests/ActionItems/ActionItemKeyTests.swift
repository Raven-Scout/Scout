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

    // MARK: Other ways in: a cross-reference and a link to a context note

    private static let crossRefDay =
        "## 🔴 Urgent\n- [ ] [#XI7391] Reply to Priya\n\n## ✅ Done\n- [x] [#IOTA] Book the room\n"

    @Test func aCrossRefFindsADoneActionItemToo() throws {
        let day = try sections(Self.crossRefDay)
        let key = try #require(ActionItemKey.tagged("#iota", in: day))
        #expect(key.tag == "IOTA")
        #expect(key.find(in: day)?.task.done == true)
    }

    @Test func aCrossRefToAnotherDayFindsNothing() throws {
        #expect(ActionItemKey.tagged("NTX", in: try sections(Self.crossRefDay)) == nil)
    }

    @Test func aContextNoteLinkOpensItsActionItem() throws {
        let day = try sections(Self.crossRefDay)
        for target in ["action-items/context/XI7391", "action-items/context/XI7391.md|why",
                       "action-items/context/xi7391#Why"] {
            guard case .item(let key) = BriefingLinkRoute.route(for: target, in: day) else {
                Issue.record("\(target) is not an action item")
                continue
            }
            #expect(key.tag == "XI7391", "\(target)")
        }
    }

    @Test func aContextNoteLinkOutsideTheDayIsANote() throws {
        #expect(BriefingLinkRoute.route(for: "action-items/context/NTX", in: try sections(Self.crossRefDay))
                == .note("action-items/context/NTX"))
    }

    @Test func anyOtherLinkIsANote() throws {
        let day = try sections(Self.crossRefDay)
        #expect(BriefingLinkRoute.route(for: "people/priya", in: day) == .note("people/priya"))
        // A note that only ends in a tag's name is not a context note.
        #expect(BriefingLinkRoute.route(for: "projects/XI7391", in: day) == .note("projects/XI7391"))
    }

    /// A link to a dated meeting file the vault has opens the meeting, named by its series until the page reads
    /// the title; one the vault lacks, or one that names no date, is a note, and only a dated one is looked up.
    @Test func aLinkToAMeetingFileOpensTheMeeting() throws {
        let path = "knowledge-base/work/meetings/platform-standup/2026-12-08.md"
        var asked: [String] = []
        let route = BriefingLinkRoute.route(for: "platform-standup/2026-12-08", in: [],
                                            resolveMeeting: { asked.append($0); return path })
        guard case .meeting(let ref) = route else {
            Issue.record("\(route) is not a meeting")
            return
        }
        // The resolved path, so the stack does not resolve it a second time.
        #expect(ref.target == path)
        #expect(ref.isResolved)
        #expect(ref.name == "platform-standup")
        #expect(ref.date == "2026-12-08")
        #expect(ref.time == nil && ref.status == nil)
        #expect(asked == ["platform-standup/2026-12-08"])
        #expect(BriefingLinkRoute.route(for: "platform-standup/2026-12-08", in: [], resolveMeeting: { _ in nil })
                == .note("platform-standup/2026-12-08"))
        asked = []
        #expect(BriefingLinkRoute.route(for: "people/priya", in: [], resolveMeeting: { asked.append($0); return path })
                == .note("people/priya"))
        #expect(asked.isEmpty, "an undated link was looked up")
        // A context note stays the action item's, whatever the resolver says.
        let day = try sections(Self.crossRefDay)
        guard case .item = BriefingLinkRoute.route(for: "action-items/context/XI7391", in: day,
                                                    resolveMeeting: { _ in path }) else {
            Issue.record("a context note link became a meeting")
            return
        }
    }

    /// A link on an action item's page to its own context note opens the note, never its own page again.
    @Test func aLinkToThePagesOwnContextNoteIsANote() throws {
        let day = try sections(Self.crossRefDay)
        let own = ActionItemKey(tag: "XI7391", subject: "Reply to Priya")
        #expect(BriefingLinkRoute.route(for: "action-items/context/XI7391|context", in: day, onPageOf: own)
                == .note("action-items/context/XI7391|context"))
        guard case .item(let other) = BriefingLinkRoute.route(for: "action-items/context/IOTA", in: day, onPageOf: own)
        else {
            Issue.record("another action item's context note is not its page")
            return
        }
        #expect(other.tag == "IOTA")
    }

    /// Sub-items have no page: a tag on a sub-line is found by neither a cross-ref nor a context-note link.
    @Test func aTagOnASubItemFindsNothing() throws {
        let day = try sections("## 🟡 To Do\n- [ ] Plan the offsite\n  - [ ] [#BBBB] Book the room\n")
        try #require(try task("Book the room", in: day).indentLevel > 0)
        #expect(ActionItemKey.tagged("BBBB", in: day) == nil)
        #expect(ActionItemKey(tag: "BBBB", subject: "Book the room").find(in: day) == nil)
        #expect(BriefingLinkRoute.route(for: "action-items/context/BBBB", in: day)
                == .note("action-items/context/BBBB"))
    }

    // MARK: The cursor after Back

    @Test func backPutsTheCursorOnTheActionItemsRowWhenItIsShown() {
        let a = UUID(), b = UUID(), c = UUID()
        #expect(BriefingBackCursor.row(for: b, place: 0, in: [a, b, c]) == b)
    }

    /// Done on its page took the action item off the list: the cursor goes to the row now in its place.
    @Test func backFromAnActionItemThatLeftTheListLandsOnItsNeighbour() {
        let a = UUID(), c = UUID(), gone = UUID()
        #expect(BriefingBackCursor.row(for: gone, place: 1, in: [a, c]) == c)
        #expect(BriefingBackCursor.row(for: nil, place: 1, in: [a, c]) == c)
        // It was the last row: the one above.
        #expect(BriefingBackCursor.row(for: gone, place: 2, in: [a, c]) == c)
        #expect(BriefingBackCursor.row(for: gone, place: 5, in: []) == nil)
        // No place known (never on the list): nothing to land on.
        #expect(BriefingBackCursor.row(for: gone, place: nil, in: [a, c]) == nil)
    }

    /// Done or Snooze on its page closed it: the cursor goes to the row now in its old place, never back onto
    /// it, even while it is still drawn (snoozed with its chip, or done with the Done section open).
    @Test func aClosedActionItemStillDrawnGivesTheCursorToTheRowInItsPlace() {
        let a = UUID(), b = UUID(), c = UUID()
        // Still where it was.
        #expect(BriefingBackCursor.row(for: b, place: 1, in: [a, b, c], closed: true) == c)
        // Moved to the bottom (the Done section).
        #expect(BriefingBackCursor.row(for: b, place: 1, in: [a, c, b], closed: true) == c)
        // It was the last row: the one above.
        #expect(BriefingBackCursor.row(for: c, place: 2, in: [a, b, c], closed: true) == b)
        #expect(BriefingBackCursor.row(for: a, place: 0, in: [a], closed: true) == nil)
        // Not closed (Back): its own row.
        #expect(BriefingBackCursor.row(for: b, place: 1, in: [a, b, c], closed: false) == b)
    }

    // MARK: Final fix wave

    /// ⌘Z right after the page's own Reopen of an untagged action item marks it done again: the key made
    /// after the Reopen finds nothing, and `toggled` follows the action item back (`followToggledPage`).
    @Test func anUndoneReopenIsFollowedBack() throws {
        let reopened = try sections("## 🟡 To Do\n- [ ] Follow up with Sam\n\n## ✅ Done\n")
        let key = ActionItemKey(try task("Follow up with Sam", in: reopened), in: reopened)
        let undone = try sections("## 🟡 To Do\n\n## ✅ Done\n- [x] Follow up with Sam\n")
        #expect(key.find(in: undone) == nil)
        let next = try #require(key.toggled(in: undone))
        #expect(next.find(in: undone)?.task.done == true)
    }

    /// A Done or a Snooze that landed closes the pages, as the prototype's `act()` does; the rest stays.
    @Test func doneAndSnoozeClosePagesReopenAndCommentsStay() {
        #expect(ActionItemsView.closesPages(after: .markDone(subject: "s", shortPrefix: nil)))
        #expect(ActionItemsView.closesPages(after: .snooze(subject: "s", shortPrefix: nil, until: Date(), fromKind: nil)))
        #expect(!ActionItemsView.closesPages(after: .reopen(subject: "s", shortPrefix: nil)))
        #expect(!ActionItemsView.closesPages(after: .addComment(subject: "s", shortPrefix: nil, text: "t", author: "alex")))
    }

    /// A link to the page's own context note goes to its Context note box, not a note page.
    @Test func theOwnContextNoteIsTold() {
        #expect(ActionItemPage.isOwnContextNote("action-items/context/XI7391.md|why", tag: "xi7391"))
        #expect(ActionItemPage.isOwnContextNote("action-items/context/XI7391#Status", tag: "XI7391"))
        #expect(!ActionItemPage.isOwnContextNote("action-items/context/IOTA", tag: "XI7391"))
        #expect(!ActionItemPage.isOwnContextNote("action-items/context/XI7391", tag: nil))
        #expect(!ActionItemPage.isOwnContextNote("people/priya", tag: "XI7391"))
    }
}
