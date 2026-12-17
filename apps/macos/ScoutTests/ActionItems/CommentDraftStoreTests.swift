import Foundation
import Testing
@testable import Scout

/// A comment write that waits until the test lets it land.
@MainActor
private final class HeldWrite {
    private(set) var count = 0
    private var waiting: CheckedContinuation<Void, Never>?
    var isHeld: Bool { waiting != nil }

    func run() async -> Bool {
        count += 1
        await withCheckedContinuation { waiting = $0 }
        return true
    }

    func release() {
        waiting?.resume()
        waiting = nil
    }
}

/// Unsent comments outlive the card's composer (`CommentDraftStore`): before,
/// the draft lived in the composer's `@State`, and a click on an expanded
/// card's title collapsed it and dropped the text without a word.
@Suite("Comment drafts")
@MainActor
struct CommentDraftStoreTests {
    static let day = "2026-04-20"

    static func task(_ subject: String, tag: String? = nil, done: Bool = false,
                     comments: [String] = [], reachable: Bool = true, indent: Int = 0,
                     id: UUID = UUID()) -> ActionTask {
        ActionTask(id: id, lineNumber: 4, done: done, subject: subject, plainSubject: subject,
                   body: "",
                   comments: comments.enumerated().map {
                       TaskComment(author: "alex", timestamp: "", text: $1, engineIndex: reachable ? $0 + 1 : nil)
                   },
                   deepLinks: [], details: [],
                   snoozedUntil: nil, carriedInFrom: nil, indentLevel: indent, shortPrefix: tag)
    }

    static func section(_ tasks: [ActionTask], archived: [ActionTask] = []) -> ActionSection {
        ActionSection(
            id: UUID(), emoji: "", title: "Urgent", kind: .urgent, tasks: tasks, bullets: [],
            tables: [], subheads: [],
            collapsed: archived.isEmpty ? [] : [.init(id: UUID(), summary: "Parked", tasks: archived,
                                                      bullets: [], tables: [])])
    }

    static func key(_ task: ActionTask, _ target: CommentDraftTarget = .new,
                    day: String = day) -> CommentDraftID {
        CommentDraftID(task: CommentDraftTaskKey(day: day, task: task), target: target)
    }

    /// An edit of comment `copy` of those that read `text`, as a row keys it.
    static func edit(_ text: String, copy: Int = 1, of copies: Int = 1) -> CommentDraftTarget {
        .edit(.init(content: TaskComment(author: "alex", timestamp: "", text: text), copy: copy), copies: copies)
    }

    // MARK: Kept across a collapse

    @Test("a draft typed, then the card collapsed and opened again: the composer opens on the text")
    func collapseAndReopenKeepsTheDraft() {
        let store = CommentDraftStore()
        let task = Self.task("Reply to Priya", tag: "TAG1")
        let key = Self.key(task)
        // What the composer's editor writes on every change.
        store.update("Ping Sam about the rollout", for: key, task: task)
        // Collapsing tears the composer down; opening the card builds a new one.
        let reopened = CommentDraftState.restored(store.text(for: key))
        #expect(reopened.expanded)
        #expect(reopened.text == "Ping Sam about the rollout")
    }

    @Test("with no kept draft the composer opens closed, as before")
    func noDraftOpensClosed() {
        let reopened = CommentDraftState.restored(CommentDraftStore().text(for: Self.key(Self.task("A"))))
        #expect(reopened == CommentDraftState())
    }

    @Test("the draft follows its task by tag when the card is renumbered")
    func taggedDraftSurvivesARenumber() {
        let store = CommentDraftStore()
        let before = Self.task("Reply to Priya", tag: "TAG1")
        store.update("draft", for: Self.key(before), task: before)
        // A run added an item above: same task, new position-derived id.
        let after = Self.task("Reply to Priya, edited", tag: "TAG1")
        #expect(store.text(for: Self.key(after)) == "draft")
    }

    @Test("a draft belongs to its day: the same tag on another day's file doesn't show it")
    func draftsAreKeptPerDay() {
        let store = CommentDraftStore()
        let task = Self.task("Reply to Priya", tag: "TAG1")
        store.update("draft", for: Self.key(task), task: task)
        #expect(store.text(for: Self.key(task, day: "2026-04-21")) == nil)
    }

    @Test("an edit to an existing comment is kept apart from the new comment")
    func editDraftsAreSeparate() {
        let store = CommentDraftStore()
        let task = Self.task("Reply to Priya")
        let edit = Self.key(task, Self.edit("Sent the RFC"))
        store.update("Sent the RFC to Alex", for: edit, task: task)
        #expect(store.text(for: edit) == "Sent the RFC to Alex")
        #expect(store.text(for: Self.key(task)) == nil)
        // Put back to the comment's own text, there is nothing to keep.
        store.update("Sent the RFC", for: edit, task: task)
        #expect(store.text(for: edit) == nil)
    }

    @Test("an emptied editor keeps nothing")
    func whitespaceIsNoDraft() {
        let store = CommentDraftStore()
        let task = Self.task("A")
        store.update("draft", for: Self.key(task), task: task)
        store.update(" \n ", for: Self.key(task), task: task)
        #expect(store.text(for: Self.key(task)) == nil)
        #expect(store.unsavedTaskNames.isEmpty)
    }

    // MARK: Discarded

    @Test("Cancel discards the kept draft")
    func cancelDiscards() {
        let store = CommentDraftStore()
        let task = Self.task("A")
        let key = Self.key(task)
        store.update("draft", for: key, task: task)
        var state = CommentDraftState.restored(store.text(for: key))
        CommentComposerView.cancel(&state, drafts: store, key: key)
        #expect(state == CommentDraftState())
        #expect(store.text(for: key) == nil)
        #expect(CommentDraftState.restored(store.text(for: key)) == CommentDraftState())
    }

    @Test("Send clears the kept draft once the write lands")
    func sendClears() async {
        let store = CommentDraftStore()
        let task = Self.task("A")
        let key = Self.key(task)
        store.update("Ping Sam", for: key, task: task)
        var written: [String] = []
        let landed = await CommentComposerView.send("Ping Sam", drafts: store, key: key) { text in
            return {
                written.append(text)
                return true
            }
        }()
        #expect(landed)
        #expect(written == ["Ping Sam"])
        #expect(store.text(for: key) == nil)
    }

    @Test("a Send that fails keeps the draft")
    func failedSendKeeps() async {
        let store = CommentDraftStore()
        let task = Self.task("A")
        let key = Self.key(task)
        store.update("Ping Sam", for: key, task: task)
        let landed = await CommentComposerView.send("Ping Sam", drafts: store, key: key) { _ in { false } }()
        #expect(!landed)
        #expect(store.text(for: key) == "Ping Sam")
    }

    @Test("a task finished with no comment editor on screen: its drafts go")
    func completingClears() {
        let store = CommentDraftStore()
        let open = Self.task("Reply to Priya", tag: "TAG1", comments: ["x"])
        let finished = Self.task("Reply to Priya", tag: "TAG1", done: true, comments: ["x"])
        store.update("draft", for: Self.key(open), task: open)
        store.update("edit", for: Self.key(open, Self.edit("x")), task: open)
        let dropped = store.reconcile(day: Self.day, sections: [Self.section([finished])])
        #expect(dropped.count == 2)
        #expect(!store.hasDraft(CommentDraftTaskKey(day: Self.day, task: open)))
    }

    @Test("a task archived with no comment editor on screen, or gone from the file: its drafts go")
    func archivingClears() {
        let store = CommentDraftStore()
        let archived = Self.task("Parked one", tag: "TAG2")
        let gone = Self.task("Gone one")
        store.update("a", for: Self.key(archived), task: archived)
        store.update("b", for: Self.key(gone), task: gone)
        store.reconcile(day: Self.day, sections: [Self.section([], archived: [archived])])
        #expect(store.text(for: Self.key(archived)) == nil)
        #expect(store.text(for: Self.key(gone)) == nil)
    }

    // MARK: The file changes under an open editor

    @Test("a task finished or archived under its open editor keeps the drafts once the card is closed",
          arguments: [false, true])
    func finishedUnderAnOpenEditorKeeps(archived: Bool) {
        let store = CommentDraftStore()
        let open = Self.task("Reply to Priya", tag: "TAG1", comments: ["x"])
        let keys = [Self.key(open), Self.key(open, Self.edit("x"))]
        for key in keys {
            store.editorOpened(key)
            store.update("typed", for: key, task: open)
        }
        let after = archived
            ? Self.section([], archived: [open])
            : Self.section([Self.task("Reply to Priya", tag: "TAG1", done: true, comments: ["x"])])
        #expect(store.reconcile(day: Self.day, sections: [after]).isEmpty)
        keys.forEach { store.editorClosed($0) }
        // The next run's write changes nothing about it.
        store.reconcile(day: Self.day, sections: [after])
        #expect(keys.map { store.text(for: $0) } == ["typed", "typed"])
        #expect(store.mark(for: keys[0].task).isDrafted)
        #expect(store.unsavedTaskNames == ["Reply to Priya"])

        // Opened again, Cancel ends it.
        keys.forEach { store.discard($0) }
        #expect(store.unsavedTaskNames.isEmpty)
    }

    @Test("an open editor whose box can't be opened again keeps its draft while on screen only: the quit prompt names it, the Draft tag doesn't show",
          arguments: ["left the file", "finished without a tag", "became a sub-task"])
    func strandedDraftLastsWhileOnScreen(how: String) {
        let store = CommentDraftStore()
        let open = Self.task("Reply to Priya")
        let key = Self.key(open)
        store.editorOpened(key)
        store.update("typed", for: key, task: open)
        #expect(store.unsavedTaskNames == ["Reply to Priya"])
        let left = switch how {
        case "left the file": [Self.task("Another one")]
        case "became a sub-task": [Self.task("Reply to Priya", indent: 1)]
        default: [Self.task("Reply to Priya", done: true)]
        }
        store.reconcile(day: Self.day, sections: [Self.section(left)])
        #expect(store.text(for: key) == "typed", "the box on screen was emptied")
        // Keep Editing goes back to the open box.
        #expect(store.unsavedTaskNames == ["Reply to Priya"])
        #expect(!store.mark(for: key.task).isDrafted)
        // Typing on, also after clearing the box, doesn't bring the tag back.
        store.update("", for: key, task: open)
        #expect(store.unsavedTaskNames.isEmpty)
        store.update("typed again", for: key, task: open)
        #expect(store.unsavedTaskNames == ["Reply to Priya"])
        #expect(!store.mark(for: key.task).isDrafted)

        store.editorClosed(key)
        #expect(store.text(for: key) == nil)
        #expect(store.unsavedTaskNames.isEmpty)
    }

    @Test("a task that comes back while its editor is still on screen keeps the draft after all")
    func strandedDraftIsRescued() {
        let store = CommentDraftStore()
        let task = Self.task("Reply to Priya")
        let key = Self.key(task)
        store.editorOpened(key)
        store.update("typed", for: key, task: task)
        store.reconcile(day: Self.day, sections: [Self.section([])])
        store.reconcile(day: Self.day, sections: [Self.section([task])])
        #expect(store.unsavedTaskNames == ["Reply to Priya"])
        store.editorClosed(key)
        #expect(store.text(for: key) == "typed")
    }

    @Test("a draft on two screens at once goes only when both have closed")
    func twoEditorsOfOneDraft() {
        let store = CommentDraftStore()
        let task = Self.task("Follow up")
        let key = Self.key(task)
        store.editorOpened(key)
        store.editorOpened(key)
        store.update("typed", for: key, task: task)
        store.reconcile(day: Self.day, sections: [Self.section([])])
        store.editorClosed(key)
        #expect(store.text(for: key) == "typed")
        store.editorClosed(key)
        #expect(store.text(for: key) == nil)
    }

    @Test("a task that gets its tag under an open editor takes the draft along")
    func editorMovesWithItsTask() {
        let store = CommentDraftStore()
        let before = Self.task("Reply to Priya"), after = Self.task("Reply to Priya", tag: "TAG1")
        store.editorOpened(Self.key(before))
        store.update("typed", for: Self.key(before), task: before)
        store.reconcile(day: Self.day, sections: [Self.section([after])])
        // The card redraws with the new file.
        store.editorMoved(from: Self.key(before), to: Self.key(after))
        store.editorClosed(Self.key(after))
        store.reconcile(day: Self.day, sections: [Self.section([after])])
        #expect(store.text(for: Self.key(after)) == "typed")
        #expect(store.text(for: Self.key(before)) == nil)
        #expect(store.unsavedTaskNames == ["Reply to Priya"])
    }

    // MARK: An untagged task gets its tag

    @Test("a closed card's drafts follow its task when a run gives it a tag")
    func closedCardsDraftsFollowANewTag() {
        let store = CommentDraftStore()
        let before = Self.task("Reply to Priya", comments: ["x"])
        let after = Self.task("Reply to Priya", tag: "TAG1", comments: ["x"])
        store.reconcile(day: Self.day, sections: [Self.section([before])])
        store.update("typed", for: Self.key(before), task: before)
        store.update("x, reworded", for: Self.key(before, Self.edit("x")), task: before)
        let dropped = store.reconcile(day: Self.day, sections: [Self.section([after, Self.task("Another one", tag: "TAG2")])])
        #expect(dropped.isEmpty)
        #expect(store.text(for: Self.key(after)) == "typed")
        #expect(store.text(for: Self.key(after, Self.edit("x"))) == "x, reworded")
        #expect(store.mark(for: Self.key(after).task).isDrafted)
        #expect(store.unsavedTaskNames == ["Reply to Priya"])
        // Nothing is left under the old key.
        #expect(store.text(for: Self.key(before)) == nil)
        #expect(!store.hasDraft(Self.key(before).task))

        // The usual rules go on from there.
        store.reconcile(day: Self.day, sections: [Self.section([
            Self.task("Reply to Priya", tag: "TAG1", done: true, comments: ["x"])])])
        #expect(store.unsavedTaskNames.isEmpty)
    }

    @Test("tagged and finished, archived, or without the edited comment, in one write: the draft goes as it would have",
          arguments: ["finished", "archived", "comment gone"])
    func taggedAndGoneInOneWrite(how: String) {
        let store = CommentDraftStore()
        let before = Self.task("Reply to Priya", comments: ["x"])
        let edit = Self.key(before, Self.edit("x"))
        store.update("x, reworded", for: edit, task: before)
        let tagged = Self.task("Reply to Priya", tag: "TAG1", done: how == "finished",
                               comments: how == "comment gone" ? [] : ["x"])
        let after = how == "archived" ? Self.section([], archived: [tagged]) : Self.section([tagged])
        #expect(store.reconcile(day: Self.day, sections: [after]).count == 1)
        #expect(store.unsavedTaskNames.isEmpty)
        #expect(!store.mark(for: Self.key(tagged).task).isDrafted)
    }

    @Test("a new tag on one of several with the subject: the draft goes to the one just tagged, never to one tagged before")
    func aTaggedNamesakeIsNotMistakenForTheTask() {
        let store = CommentDraftStore()
        let untagged = Self.task("Follow up")
        let namesake = Self.task("Follow up", tag: "TAG1")
        store.reconcile(day: Self.day, sections: [Self.section([namesake, untagged])])
        store.update("typed", for: Self.key(untagged), task: untagged)
        let tagged = Self.task("Follow up", tag: "TAG2")
        store.reconcile(day: Self.day, sections: [Self.section([namesake, tagged])])
        #expect(store.text(for: Self.key(tagged)) == "typed")
        #expect(store.text(for: Self.key(namesake)) == nil)

        // And when the untagged one leaves the file, its draft goes with it.
        let other = CommentDraftStore()
        other.reconcile(day: Self.day, sections: [Self.section([namesake, untagged])])
        other.update("typed", for: Self.key(untagged), task: untagged)
        other.reconcile(day: Self.day, sections: [Self.section([namesake])])
        #expect(other.text(for: Self.key(namesake)) == nil, "the draft turned up on another item")
        #expect(other.unsavedTaskNames.isEmpty)
    }

    /// Two untagged tasks with one subject, which share a draft, and the file
    /// after one write gave each its tag; a third had its tag all along.
    static let twins = [task("Follow up"), task("Follow up"), task("Follow up", tag: "TAG3")]
    static let taggedTwins = [task("Follow up", tag: "TAG1"), task("Follow up", tag: "TAG2"), twins[2]]

    @Test("two namesakes tagged in one write: the text is on both cards, and each is its own draft from then on",
          arguments: [false, true])
    func twoNewTagsBothGetTheText(open: Bool) {
        let store = CommentDraftStore()
        let old = Self.key(Self.twins[0]), keys = Self.taggedTwins.map { Self.key($0) }
        store.reconcile(day: Self.day, sections: [Self.section(Self.twins)])
        if open { store.editorOpened(old) }
        store.update("typed", for: old, task: Self.twins[0])
        #expect(store.reconcile(day: Self.day, sections: [Self.section(Self.taggedTwins)]).isEmpty)
        if open { store.editorMoved(from: old, to: keys[0]) }
        #expect(keys.map { store.text(for: $0) } == ["typed", "typed", nil], "or the one tagged before got it")
        #expect(keys.map { store.mark(for: $0.task).isDrafted } == [true, true, false])
        #expect(store.text(for: old) == nil)

        store.update("typed on", for: keys[0], task: Self.taggedTwins[0])
        #expect(store.text(for: keys[1]) == "typed")
        store.discard(keys[0])
        if open { store.editorClosed(keys[0]) }
        store.reconcile(day: Self.day, sections: [Self.section(Self.taggedTwins)])
        #expect(keys.map { store.text(for: $0) } == [nil, "typed", nil])
        #expect(store.unsavedTaskNames == ["Follow up"])
    }

    @Test("a write under way when two namesakes get their tags: neither card offers Send; both copies go if it lands, stay if it fails",
          arguments: [true, false])
    func twoNewTagsDuringASend(lands: Bool) async {
        let store = CommentDraftStore()
        let old = Self.key(Self.twins[0]), keys = Self.taggedTwins.prefix(2).map { Self.key($0) }
        store.update("Ping Sam", for: old, task: Self.twins[0])
        let write = HeldWrite()
        let first = Task { @MainActor in await store.send(for: old) { _ = await write.run(); return lands } }
        while !write.isHeld { await Task.yield() }
        store.reconcile(day: Self.day, sections: [Self.section(Self.taggedTwins)])
        let seen = keys.map { store.sendState(for: $0) }
        for (key, state) in zip(keys, seen) {
            #expect(store.text(for: key) == "Ping Sam")
            #expect(state.inFlight)
            #expect(await store.send(for: key) { true } == false)
        }

        write.release()
        #expect(await first.value == lands)
        for (key, state) in zip(keys, seen) {
            #expect(!state.inFlight)
            #expect(state.landed == (lands ? 1 : 0))
            // A card drawn again as the write ends still sees that it landed.
            #expect(store.sendState(for: key).landed == state.landed)
            #expect(store.text(for: key) == (lands ? nil : "Ping Sam"))
        }
        guard !lands else { return }

        // Sent again from one card: the other's copy, and its Send, are its own.
        var otherInFlight = true
        let resent = await store.send(for: keys[0]) {
            otherInFlight = store.sendState(for: keys[1]).inFlight
            return true
        }
        #expect(resent && !otherInFlight)
        #expect(keys.map { store.text(for: $0) } == [nil, "Ping Sam"])
        #expect(store.sendState(for: keys[1]).landed == 0 && seen[1].landed == 0)
    }

    @Test("tagged and finished under an open editor: the draft stays, also when the card is built anew instead of redrawn",
          arguments: [true, false])
    func taggedUnderAnOpenEditor(redrawn: Bool) {
        let store = CommentDraftStore()
        let before = Self.task("Reply to Priya")
        let after = Self.task("Reply to Priya", tag: "TAG1", done: true)
        store.editorOpened(Self.key(before))
        store.update("typed", for: Self.key(before), task: before)
        store.reconcile(day: Self.day, sections: [Self.section([after])])
        if redrawn {
            store.editorMoved(from: Self.key(before), to: Self.key(after))
            store.editorClosed(Self.key(after))
        } else {
            store.editorClosed(Self.key(before))
        }
        store.reconcile(day: Self.day, sections: [Self.section([after])])
        #expect(store.text(for: Self.key(after)) == "typed")
        #expect(store.unsavedTaskNames == ["Reply to Priya"])
    }

    @Test("tagged under an open edit whose comment is gone too: kept on screen only")
    func taggedUnderAStrandedEdit() {
        let store = CommentDraftStore()
        let before = Self.task("Reply to Priya", comments: ["x"])
        let after = Self.task("Reply to Priya", tag: "TAG1")
        let old = Self.key(before, Self.edit("x")), new = Self.key(after, Self.edit("x"))
        store.editorOpened(old)
        store.update("x, reworded", for: old, task: before)
        store.reconcile(day: Self.day, sections: [Self.section([after])])
        store.editorMoved(from: old, to: new)
        #expect(store.text(for: new) == "x, reworded")
        #expect(store.unsavedTaskNames == ["Reply to Priya"])
        #expect(!store.mark(for: new.task).isDrafted)
        store.editorClosed(new)
        #expect(store.unsavedTaskNames.isEmpty)
    }

    @Test("a write under way when its task gets a tag: not offered again meanwhile, and the moved draft goes once it lands",
          arguments: [true, false], [false, true])
    func taggedDuringASend(lands: Bool, edit: Bool) async {
        let store = CommentDraftStore()
        let before = Self.task("Reply to Priya", comments: ["x"])
        let after = Self.task("Reply to Priya", tag: "TAG1", comments: ["x"])
        let target = edit ? Self.edit("x") : .new
        let old = Self.key(before, target), new = Self.key(after, target)
        store.update("Ping Sam", for: old, task: before)
        let write = HeldWrite()
        let first = Task { @MainActor in await store.send(for: old) { _ = await write.run(); return lands } }
        while !write.isHeld { await Task.yield() }

        store.reconcile(day: Self.day, sections: [Self.section([after])])
        #expect(store.text(for: new) == "Ping Sam")
        let state = store.sendState(for: new)
        #expect(state.inFlight, "Send is offered a second time")
        #expect(await store.send(for: new) { true } == false)
        // Another run's write meanwhile.
        store.reconcile(day: Self.day, sections: [Self.section([after])])

        write.release()
        #expect(await first.value == lands)
        #expect(!state.inFlight)
        #expect(state.landed == (lands ? 1 : 0))
        #expect(store.text(for: new) == (lands ? nil : "Ping Sam"))
        #expect(store.mark(for: new.task).isDrafted == !lands)
        #expect(store.unsavedTaskNames == (lands ? [] : ["Reply to Priya"]))
    }

    @Test("an open task keeps its draft through a reparse; another day's drafts are left alone")
    func openTaskKeeps() {
        let store = CommentDraftStore()
        let task = Self.task("Reply to Priya", tag: "TAG1")
        store.update("today", for: Self.key(task), task: task)
        store.update("tomorrow", for: Self.key(task, day: "2026-04-21"), task: task)
        store.reconcile(day: Self.day, sections: [Self.section([task])])
        store.reconcile(day: "2026-04-22", sections: [])
        #expect(store.text(for: Self.key(task)) == "today")
        #expect(store.text(for: Self.key(task, day: "2026-04-21")) == "tomorrow")
    }

    @Test("a draft begun on a done task (one with a tag takes comments) isn't a completion")
    func draftOnADoneTaskKeeps() {
        let store = CommentDraftStore()
        let done = Self.task("Shipped", tag: "TAG3", done: true)
        store.update("follow-up", for: Self.key(done), task: done)
        store.reconcile(day: Self.day, sections: [Self.section([done])])
        #expect(store.text(for: Self.key(done)) == "follow-up")
    }

    @Test("a draft typed on an archived card survives the next reparse (a scheduled run's write, say)")
    func draftOnAnArchivedCardKeeps() {
        let store = CommentDraftStore()
        let parked = Self.task("Parked one", tag: "TAG2")
        // The card is drawn from this parse, in its archive region.
        store.reconcile(day: Self.day, sections: [Self.section([], archived: [parked])])
        store.update("still relevant", for: Self.key(parked), task: parked)
        store.reconcile(day: Self.day, sections: [Self.section([], archived: [parked])])
        #expect(store.text(for: Self.key(parked)) == "still relevant")
        // Back out of the archive, it stays too; gone from the file, it goes.
        store.reconcile(day: Self.day, sections: [Self.section([parked])])
        #expect(store.text(for: Self.key(parked)) == "still relevant")
        store.reconcile(day: Self.day, sections: [Self.section([])])
        #expect(store.text(for: Self.key(parked)) == nil)
    }

    @Test("a draft on a live card still goes when its task is archived")
    func archivingALiveTaskStillClears() {
        let store = CommentDraftStore()
        let task = Self.task("Reply to Priya", tag: "TAG1")
        store.reconcile(day: Self.day, sections: [Self.section([task])])
        store.update("draft", for: Self.key(task), task: task)
        store.reconcile(day: Self.day, sections: [Self.section([], archived: [task])])
        #expect(store.unsavedTaskNames.isEmpty)
    }

    @Test("an edit is kept by what its comment says: one added or deleted above changes nothing")
    func editFollowsAMovedComment() {
        let store = CommentDraftStore()
        let before = Self.task("Reply to Priya", tag: "TAG1", comments: ["First", "Sent the RFC"])
        let edit = Self.key(before, Self.edit("Sent the RFC"))
        store.update("Sent the RFC to Alex", for: edit, task: before)
        for comments in [["Sent the RFC"], ["New", "First", "Sent the RFC"]] {
            store.reconcile(day: Self.day, sections: [Self.section([
                Self.task("Reply to Priya", tag: "TAG1", comments: comments)])])
            #expect(store.text(for: edit) == "Sent the RFC to Alex")
        }
        #expect(store.unsavedTaskNames == ["Reply to Priya"])
    }

    @Test("an edit whose comment is gone, or has one more or one less like it, goes: no ghost Draft tag",
          arguments: [["Something else"], ["ok"], ["ok", "ok", "ok"]])
    func orphanedEditIsDropped(after: [String]) {
        let store = CommentDraftStore()
        let before = Self.task("Reply to Priya", tag: "TAG1", comments: ["ok", "ok"])
        let edit = Self.key(before, Self.edit("ok", copy: 1, of: 2))
        let mark = store.mark(for: edit.task)
        let section = Self.section([Self.task("Reply to Priya", tag: "TAG1", comments: after)])
        for onScreen in [false, true] {
            if onScreen { store.editorOpened(edit) }
            store.update("ok then", for: edit, task: before)
            store.reconcile(day: Self.day, sections: [Self.section([before])])
            #expect(mark.isDrafted)
            store.reconcile(day: Self.day, sections: [section])
            #expect(store.text(for: edit) == (onScreen ? "ok then" : nil))
            #expect(!mark.isDrafted)
            #expect(store.unsavedTaskNames == (onScreen ? ["Reply to Priya"] : []))
            if onScreen { store.editorClosed(edit) }
            #expect(store.text(for: edit) == nil)
            #expect(store.unsavedTaskNames.isEmpty)
        }
    }

    @Test("an edit of a comment scoutctl can't reach any more goes")
    func unreachableCommentsEditIsDropped() {
        let store = CommentDraftStore()
        let task = Self.task("Reply to Priya", tag: "TAG1", comments: ["ok"])
        let edit = Self.key(task, Self.edit("ok"))
        store.update("ok then", for: edit, task: task)
        let after = Self.task("Reply to Priya", tag: "TAG1", comments: ["ok"], reachable: false)
        store.reconcile(day: Self.day, sections: [Self.section([after])])
        #expect(store.text(for: edit) == nil)
    }

    @Test("a second Send while one is on its way is refused, and the rebuilt composer sees it")
    func sendInFlightIsNotRepeated() async {
        let store = CommentDraftStore()
        let task = Self.task("A")
        let key = Self.key(task)
        store.update("Ping Sam", for: key, task: task)
        let state = store.sendState(for: key)
        let write = HeldWrite()
        let first = Task { @MainActor in
            await CommentComposerView.send("Ping Sam", drafts: store, key: key) { _ in { await write.run() } }()
        }
        while !write.isHeld { await Task.yield() }
        // Collapse and reopen: the composer built again reads the same state.
        #expect(store.sendState(for: key) === state)
        #expect(state.inFlight)
        let second = await CommentComposerView.send("Ping Sam", drafts: store, key: key) { _ in { await write.run() } }()
        #expect(!second)
        write.release()
        #expect(await first.value)
        #expect(write.count == 1)
        #expect(!state.inFlight)
        #expect(state.landed == 1)
        #expect(store.text(for: key) == nil)
    }

    @Test("a new comment typed while one is on its way is kept when that one lands")
    func textTypedDuringASendIsKept() async {
        let store = CommentDraftStore()
        let task = Self.task("A", tag: "TAG1")
        let key = Self.key(task)
        store.update("Ping Sam", for: key, task: task)
        let write = HeldWrite()
        let first = Task { @MainActor in
            await CommentComposerView.send("Ping Sam", drafts: store, key: key) { _ in { await write.run() } }()
        }
        while !write.isHeld { await Task.yield() }
        store.discard(key)
        store.update("And Alex", for: key, task: task)
        write.release()
        #expect(await first.value)
        #expect(store.text(for: key) == "And Alex")
    }

    @Test("marks are pruned: only this file's cards and kept drafts hold one")
    func marksArePruned() {
        let store = CommentDraftStore()
        let here = Self.task("Here", tag: "TAG1")
        let gone = Self.task("Gone", tag: "TAG2")
        let drafted = Self.task("Drafted", tag: "TAG3")
        let hereMark = store.mark(for: CommentDraftTaskKey(day: Self.day, task: here))
        let goneMark = store.mark(for: CommentDraftTaskKey(day: Self.day, task: gone))
        let otherDay = store.mark(for: CommentDraftTaskKey(day: "2026-04-19", task: here))
        store.update("draft", for: Self.key(drafted, day: "2026-04-19"), task: drafted)
        let draftedMark = store.mark(for: CommentDraftTaskKey(day: "2026-04-19", task: drafted))
        store.reconcile(day: Self.day, sections: [Self.section([here])])
        #expect(store.mark(for: CommentDraftTaskKey(day: Self.day, task: here)) === hereMark)
        #expect(store.mark(for: CommentDraftTaskKey(day: "2026-04-19", task: drafted)) === draftedMark)
        #expect(store.mark(for: CommentDraftTaskKey(day: Self.day, task: gone)) !== goneMark)
        #expect(store.mark(for: CommentDraftTaskKey(day: "2026-04-19", task: here)) !== otherDay)
    }

    @Test("two untagged tasks with the same subject share one draft; it goes only when both are done")
    func namesakesShareADraft() {
        let store = CommentDraftStore()
        let first = Self.task("Follow up")
        let second = Self.task("Follow up")
        store.update("draft", for: Self.key(first), task: first)
        // One key for both: scoutctl refuses an ambiguous subject, so a Send
        // from either fails and keeps the draft; it can't land on the other.
        #expect(Self.key(first) == Self.key(second))
        #expect(store.text(for: Self.key(second)) == "draft")
        store.reconcile(day: Self.day, sections: [Self.section([Self.task("Follow up", done: true), second])])
        #expect(store.text(for: Self.key(first)) == "draft")
        store.reconcile(day: Self.day, sections: [Self.section([Self.task("Follow up", done: true),
                                                               Self.task("Follow up", done: true)])])
        #expect(store.text(for: Self.key(first)) == nil)
    }

    @Test("the document service reconciles on load: a completed task's draft goes, an open one's stays")
    func serviceReconcilesOnLoad() async throws {
        let dir = try DocumentServiceReparseTests.tmpDir()
        let date = DocumentServiceReparseTests.day(2026, 4, 20)
        try """
        # Action Items — synthetic

        ## 🔴 Urgent

        - [ ] [#TAG1] **Reply to Priya** — about the rollout
        - [x] [#TAG2] **Book travel** — for Sam

        """.write(to: dir.appendingPathComponent("action-items-2026-04-20.md"), atomically: true, encoding: .utf8)
        let store = CommentDraftStore()
        let open = Self.task("Reply to Priya", tag: "TAG1")
        let completed = Self.task("Book travel", tag: "TAG2")
        let day = ActionItemsDay.stem(for: date)
        store.update("keep", for: Self.key(open, day: day), task: open)
        store.update("drop", for: Self.key(completed, day: day), task: completed)
        let service = ActionItemsDocumentService(directory: dir, fileEvents: NoopFS(), drafts: store)
        await service.load(date: date)
        #expect(store.text(for: Self.key(open, day: day)) == "keep")
        #expect(store.text(for: Self.key(completed, day: day)) == nil)
    }

    // MARK: A card that shows another task now

    /// An open editor's card taken over by another task: `ActionTask.id` is
    /// the row's place and its title without the tag, so when the untagged
    /// row leaves the file, a namesake below it takes over its card and the
    /// editor's key changes. Before, the draft moved onto that task, over any
    /// draft of its own, and a Send would have posted it there.
    @Test("a card that shows another task now never puts its draft on that one",
          arguments: ["a namesake tagged before", "one with a draft of its own", "a namesake tagged now, the task still in the file"])
    func reusedCardKeepsTheDraftApart(how: String) {
        let store = CommentDraftStore()
        let mine = Self.task("Reply to Priya")
        let other = Self.task("Reply to Priya", tag: how == "a namesake tagged before" ? "TAG2" : "TAG3")
        let (old, new) = (Self.key(mine), Self.key(other))
        let before = how == "a namesake tagged before" ? [mine, other] : [mine]
        store.reconcile(day: Self.day, sections: [Self.section(before)])
        store.editorOpened(old)
        store.update("typed", for: old, task: mine)
        if how == "one with a draft of its own" { store.update("theirs", for: new, task: other) }
        // The untagged row left the file, or moved down below a namesake
        // tagged in the same write: `keysAfterTagging`'s guard that the task
        // has left the file.
        let after = how == "a namesake tagged now, the task still in the file" ? [other, Self.task("Reply to Priya")] : [other]
        store.reconcile(day: Self.day, sections: [Self.section(after)])
        #expect(store.text(for: new) == (how == "one with a draft of its own" ? "theirs" : nil),
                "the parse didn't move it either")
        store.editorMoved(from: old, to: new)
        #expect(store.text(for: new) == (how == "one with a draft of its own" ? "theirs" : nil),
                "the editor reloads this, not the text from the other task")
        #expect(store.text(for: old) == "typed")
        #expect(store.unsavedTaskNames.contains("Reply to Priya"))
        store.editorClosed(new)
        #expect(store.text(for: old) == "typed", "not the closing editor's to drop")
    }

    /// A tagged task is never another one given a tag: its key has no
    /// tagging to follow. Before, nothing about it refused the move.
    @Test("a tagged item's card taken over by another item with its title keeps the draft apart",
          arguments: ["tagged", "untagged"])
    func taggedCardTakenOver(by kind: String) {
        let store = CommentDraftStore()
        let mine = Self.task("Follow up", tag: "TAG1")
        let other = kind == "tagged" ? Self.task("Follow up", tag: "TAG2") : Self.task("Follow up")
        let (old, new) = (Self.key(mine), Self.key(other))
        store.reconcile(day: Self.day, sections: [Self.section([mine, other])])
        store.editorOpened(old)
        store.update("x", for: old, task: mine)
        // A run deletes the TAG1 line; the other row slides into its card.
        store.reconcile(day: Self.day, sections: [Self.section([other])])
        store.editorMoved(from: old, to: new)
        #expect(store.text(for: new) == nil, "a Send would post it there")
        #expect(store.text(for: old) == "x")
        #expect(!store.mark(for: new.task).isDrafted)
    }

    @Test("two namesakes tagged in one write as one is finished or archived: once the editor is on the open one, the closed one's copy goes",
          arguments: ["finished", "archived"])
    func twoNewTagsOneClosed(how: String) {
        let store = CommentDraftStore()
        let old = Self.key(Self.twins[0])
        let closed = Self.task("Follow up", tag: "TAG2", done: how == "finished")
        let open = Self.taggedTwins[0]
        store.reconcile(day: Self.day, sections: [Self.section(Self.twins)])
        store.editorOpened(old)
        store.update("typed", for: old, task: Self.twins[0])
        let after = how == "finished"
            ? [Self.section([open, closed, Self.twins[2]])]
            : [Self.section([open, Self.twins[2]], archived: [closed])]
        store.reconcile(day: Self.day, sections: after)
        store.editorMoved(from: old, to: Self.key(open))
        #expect(store.text(for: Self.key(open)) == "typed")
        #expect(store.text(for: Self.key(closed)) == nil, "no ghost Draft tag on the \(how) one")
        store.editorClosed(Self.key(open))
        store.reconcile(day: Self.day, sections: after)
        #expect(store.text(for: Self.key(open)) == "typed")
    }

    // MARK: Done in the List

    /// The Board refuses Done on an untagged item while a comment is typed
    /// (`UnsentCommentError`); the List finished it, its card moved to Done
    /// under a new id, and the draft went without a word.
    @Test("Done on an untagged card with a kept comment is refused in the Board's words; a tagged one keeps its box")
    func doneWaitsForTheComment() {
        let store = CommentDraftStore()
        let plain = Self.task("Ping Sam"), tagged = Self.task("Reply to Priya", tag: "TAG1")
        func refused(_ task: ActionTask) -> Bool {
            TaskCardView.finishingLosesADraft(.markDone(subject: task.matchableSubject, shortPrefix: task.shortPrefix),
                                              task: task, hasDraft: store.hasDraft(Self.key(task).task))
        }
        #expect(!refused(plain))
        store.update("typed", for: Self.key(plain), task: plain)
        store.update("typed", for: Self.key(tagged), task: tagged)
        #expect(refused(plain))
        #expect(!refused(tagged))
        #expect(!TaskCardView.finishingLosesADraft(.snooze(subject: "Ping Sam", shortPrefix: nil, until: Date(), fromKind: nil),
                                                   task: plain, hasDraft: true))
        store.discard(Self.key(plain))
        store.update("an edit", for: Self.key(plain, Self.edit("x")), task: plain)
        #expect(refused(plain), "an edit is lost with the box too")
        let refusal = UnsentCommentError().errorDescription
        #expect(refusal == "Send or cancel your comment first, then mark this done.")
        // Cancel takes the refusal away with the draft; another error stays.
        #expect(TaskCardView.errorAfterDraftChange(refusal, drafted: false) == nil)
        #expect(TaskCardView.errorAfterDraftChange(refusal, drafted: true) == refusal)
        #expect(TaskCardView.errorAfterDraftChange("Couldn't save.", drafted: false) == "Couldn't save.")
    }

    // MARK: The Draft marker

    @Test("the Draft marker shows on a collapsed card only while a draft exists")
    func markerFollowsTheDraft() {
        let store = CommentDraftStore()
        let task = Self.task("Reply to Priya", tag: "TAG1")
        let mark = store.mark(for: CommentDraftTaskKey(day: Self.day, task: task))
        #expect(!TaskCardView.showsDraftMarker(expanded: false, hasDraft: mark.isDrafted))
        store.update("draft", for: Self.key(task), task: task)
        #expect(TaskCardView.showsDraftMarker(expanded: false, hasDraft: mark.isDrafted))
        // Open, the draft itself is on screen.
        #expect(!TaskCardView.showsDraftMarker(expanded: true, hasDraft: mark.isDrafted))
        store.discard(Self.key(task))
        #expect(!TaskCardView.showsDraftMarker(expanded: false, hasDraft: mark.isDrafted))
    }

    @Test("a mark asked for after the draft began starts on")
    func lateMarkStartsOn() {
        let store = CommentDraftStore()
        let task = Self.task("A")
        store.update("draft", for: Self.key(task), task: task)
        #expect(store.mark(for: CommentDraftTaskKey(day: Self.day, task: task)).isDrafted)
    }

    @Test("another task's draft doesn't mark this card")
    func markIsPerTask() {
        let store = CommentDraftStore()
        let mine = Self.task("Mine", tag: "TAG1")
        let other = Self.task("Other", tag: "TAG2")
        let mark = store.mark(for: CommentDraftTaskKey(day: Self.day, task: mine))
        store.update("draft", for: Self.key(other), task: other)
        #expect(!mark.isDrafted)
    }

    // MARK: Quit

    @Test("quitting with an unsent comment asks first and names its task")
    func quitPromptNamesTheTask() {
        let store = CommentDraftStore()
        let task = Self.task("Reply to Priya")
        store.update("draft", for: Self.key(task), task: task)
        store.update("edit", for: Self.key(task, Self.edit("x")), task: task)
        #expect(store.unsavedTaskNames == ["Reply to Priya"])
        #expect(AppDelegate.unsavedDraftsMessage(notes: [], slots: [], comments: store.unsavedTaskNames)
                == "1 action item has an unsent comment (Reply to Priya). Quitting discards them.")
    }
}
