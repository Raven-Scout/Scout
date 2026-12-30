import Foundation
import Observation
import SwiftUI

/// The task an Action Items comment draft belongs to: the day's file and the
/// task in it, by `[#TAG]`, else by subject.
///
/// Not `ActionTask.id`: that encodes the row's position, so a scheduled run
/// adding an item above renumbers the card, and the draft would be lost the
/// way it was when it lived in the composer's `@State`. The day is part of
/// the key because a carried task keeps its tag on every day's file, and a
/// draft typed on one day must not turn up, and be sent, on another.
nonisolated struct CommentDraftTaskKey: Hashable, Sendable {
    /// `ActionItemsDay.stem` of the file: `YYYY-MM-DD`.
    let day: String
    /// `#TAG`, or `subject:` and the matchable subject for an untagged task.
    let task: String

    init(day: String, task: ActionTask) {
        self.day = day
        self.task = Self.identity(of: task)
    }

    fileprivate init(day: String, identity: String) {
        self.day = day
        task = identity
    }

    init(task: ActionTask, displayedDate: Date) {
        self.init(day: ActionItemsDay.stem(for: displayedDate), task: task)
    }

    static func identity(of task: ActionTask) -> String {
        if let tag = task.shortPrefix { return "#" + tag }
        return untaggedIdentity(of: task)
    }

    /// What `task` is known as without its tag, or was before it got one.
    static func untaggedIdentity(of task: ActionTask) -> String {
        "subject:" + task.matchableSubject
    }
}

/// Which comment of a task a draft is for.
nonisolated enum CommentDraftTarget: Hashable, Sendable {
    /// The composer's new comment.
    case new
    /// An edit of a comment, known as its row is (`CommentListView.Row.ID`):
    /// by what it says, not by its place. `copies` is how many comments of the
    /// task read the same when the edit began, this one included. One more or
    /// one less of them, and nothing says which one the edit was for.
    case edit(CommentListView.Row.ID, copies: Int)
}

/// One draft: the task it belongs to, and which comment of it.
nonisolated struct CommentDraftID: Hashable, Sendable {
    let task: CommentDraftTaskKey
    let target: CommentDraftTarget
}

/// Whether one task holds a comment draft. One per task, so a draft appearing
/// on one card redraws that card only: the List draws every card (a plain
/// `VStack`, #83), and a published set would redraw them all.
@MainActor
@Observable
final class CommentDraftMark {
    fileprivate(set) var isDrafted = false
}

/// One draft's write while it is on its way. It outlives the editor that
/// sent it: collapse the card mid-Send and open it again, and the rebuilt
/// editor sees the write still going (no second Send) and, once it lands,
/// closes as the first one would have.
@MainActor
@Observable
final class CommentSendState {
    fileprivate(set) var inFlight = false
    /// Counts the writes that landed, for an editor to close on.
    fileprivate(set) var landed = 0
    /// The draft as it was when the write began.
    fileprivate(set) var sent: String?

    /// `other`, now finished, for one of the drafts that shared it.
    fileprivate convenience init(after other: CommentSendState) {
        self.init()
        (landed, sent) = (other.landed, other.sent)
    }
}

/// Unsent Action Items comments, new and edited, kept for the app's lifetime
/// so that collapsing a card, which tears its composer and comment editors
/// down, never drops what the owner typed. The editors write their text here
/// on every change and read it back when they are built again. Same model as
/// `SlotDraftStore`.
///
/// A draft goes when
/// - the owner cancels it (Cancel in the composer or the comment editor),
/// - it lands (Send or Save, once the write succeeds; a failed write keeps it,
///   and so does a new comment's text that changed since Send),
/// - its editor is emptied, or an edit is put back to the comment's text,
/// - its task is completed or archived while no editor for it is on screen,
/// - its box can't be opened again and is not on screen: the task left the
///   file or takes no comments (finished without a `[#TAG]`), or the comment
///   being edited is gone, can't be written to, or has one more or one less
///   beside it that reads the same.
///
/// An editor on screen never loses its text to a change of the file:
/// - finished or archived under it, the draft stays for as long as the box can
///   be opened again, from the task's card or the Board's details panel;
/// - when the box can't be opened again, the draft lasts until the editor
///   closes. The quit prompt names it, since the open box is still there to
///   copy from; the Draft marker, which points to a box to open, leaves it out.
///   A card taken over by another task is the exception (`editorMoved`): its
///   editor shows that task's own draft, so this text leaves the screen. The
///   quit prompt still names it until the next parse drops it.
///
/// A task that gets its `[#TAG]` takes its drafts along, with its card open or
/// closed. Two with one subject tagged in one write each get a copy, since
/// nothing says which the draft was for (`keysAfterTagging`).
///
/// `reconcile` applies the rules about the file each time a day's file parses.
///
/// Two untagged tasks with the same subject share one key, so they share a
/// draft: it shows on both cards. Nothing can land on the wrong one, since
/// `scoutctl` refuses an ambiguous subject and a failed Send keeps the draft.
///
/// Never written to the vault, or anywhere else: in memory only, so
/// `AppDelegate` asks before quitting while any remain.
@MainActor
final class CommentDraftStore {
    static let shared = CommentDraftStore()

    private struct Entry: Equatable {
        var text: String
        /// The task's subject, for the quit prompt.
        var label: String
        /// The task was done when last looked at (a done task with a `[#TAG]`
        /// takes comments), so finding it done isn't a completion.
        var wasDone: Bool
        /// The card was in an archive region when last looked at, so finding
        /// it there isn't an archiving.
        var wasArchived: Bool
        /// The tagged tasks with this task's subject when last looked at: one
        /// of those is another task, not this one with a new tag.
        var namesakes: Set<String>
    }

    /// A day's file as last parsed, its tasks by `CommentDraftTaskKey.task`.
    private struct ParsedDay {
        let day: String
        let live: [String: [ActionTask]]
        let parked: [String: [ActionTask]]
        /// The tagged tasks, by what they would be known as without the tag.
        let tagged: [String: Set<String>]

        init(day: String, sections: [ActionSection]) {
            self.day = day
            let shown = sections.flatMap(\.tasks), archived = sections.flatMap(\.collapsed).flatMap(\.tasks)
            // Two untagged tasks can share a subject, so an identity can have
            // more than one task.
            live = Dictionary(grouping: shown, by: CommentDraftTaskKey.identity(of:))
            parked = Dictionary(grouping: archived, by: CommentDraftTaskKey.identity(of:))
            tagged = Dictionary(grouping: (shown + archived).filter { $0.shortPrefix != nil },
                                by: CommentDraftTaskKey.untaggedIdentity(of:))
                .mapValues { Set($0.map(CommentDraftTaskKey.identity(of:))) }
        }

        func tasks(_ identity: String) -> [ActionTask] { live[identity, default: []] + parked[identity, default: []] }
        /// The task sits only in an archive region, or nowhere.
        func isArchived(_ identity: String) -> Bool { live[identity] == nil }
        func canOpen(_ key: CommentDraftID) -> Bool {
            tasks(key.task.task).contains { CommentDraftStore.offers(key.target, on: $0) }
        }
    }

    private var entries: [CommentDraftID: Entry] = [:]
    private var marks: [CommentDraftTaskKey: CommentDraftMark] = [:]
    private var sends: [CommentDraftID: CommentSendState] = [:]
    /// How many editors are on screen per draft, with or without text.
    private var onScreen: [CommentDraftID: Int] = [:]
    /// Those on screen whose box can't be opened again once it closes.
    private var stranded: Set<CommentDraftID> = []
    /// The day parsed last: where a draft begun now was typed.
    private var parsed: ParsedDay?
    /// Drafts the last `reconcile` copied from an open editor's key to more
    /// than one newly tagged namesake, with the draft as it was before: once
    /// the editor redraws under one of them, a copy on another one finished or
    /// archived in that write goes, as it would have had no editor been open.
    private var movedTogether: [CommentDraftID: (keys: [CommentDraftID], before: Entry)] = [:]

    func text(for key: CommentDraftID) -> String? { entries[key]?.text }

    /// Record `text` for `key`, typed into `task`'s card. Text with nothing
    /// but whitespace, or an edit back at the comment's own text, removes the
    /// entry: there is nothing to keep.
    func update(_ text: String, for key: CommentDraftID, task: ActionTask) {
        if Self.isEmpty(text, for: key.target) {
            entries[key] = nil
        } else {
            let old = entries[key]
            entries[key] = Entry(text: text, label: task.plainSubject,
                                 wasDone: old?.wasDone ?? task.done,
                                 wasArchived: old?.wasArchived ?? isArchived(key.task),
                                 namesakes: old?.namesakes ?? file(of: key.task)?.tagged[key.task.task] ?? [])
        }
        syncMark(key.task)
    }

    /// The file `task` is in, when it is the one parsed last.
    private func file(of task: CommentDraftTaskKey) -> ParsedDay? {
        parsed.flatMap { $0.day == task.day ? $0 : nil }
    }

    private func isArchived(_ task: CommentDraftTaskKey) -> Bool {
        guard let file = file(of: task), file.parked[task.task] != nil else { return false }
        return file.isArchived(task.task)
    }

    // MARK: Editors on screen

    /// An editor for `key` came on screen (`keepsDraft(_:in:)`).
    func editorOpened(_ key: CommentDraftID) {
        onScreen[key, default: 0] += 1
    }

    /// An editor for `key` left the screen: a draft that could only be reached
    /// there goes with it.
    func editorClosed(_ key: CommentDraftID) {
        guard let count = onScreen[key] else { return }
        if count > 1 {
            onScreen[key] = count - 1
            return
        }
        onScreen[key] = nil
        if stranded.remove(key) != nil { discard(key) }
    }

    /// The open editor's task goes by another key now: a run gave it a
    /// `[#TAG]`, say. Its draft goes along, unless `reconcile` moved it.
    ///
    /// Or the editor shows another task now: a card's id is its row's place,
    /// so when a row leaves the file the one below takes over its card. The
    /// draft goes along only to a task that is this one given its tag, by the
    /// rule `reconcile` moves drafts by (`keysAfterTagging`), and never over a
    /// draft of its own. Otherwise it stays where it was, and the editor shows
    /// the other task's own draft (`keepsDraft`'s `reload`): the text leaves
    /// the screen, and the quit prompt names it until the next parse finds it
    /// can't be opened and drops it.
    func editorMoved(from old: CommentDraftID, to new: CommentDraftID) {
        guard old != new else { return }
        editorOpened(new)
        if let entry = entries[old] {
            if carries(entry, from: old, to: new) {
                moveDraft(from: old, to: [new])
            } else {
                // Not the editor's draft to drop on the way out.
                stranded.remove(old)
            }
        }
        if let file = file(of: new.task), !file.canOpen(new) { stranded.insert(new) }
        settleCopies(of: old, keptBy: new)
        editorClosed(old)
        if entries[old] == nil, onScreen[old] == nil, sends[old]?.inFlight != true { sends[old] = nil }
        syncMark(new.task)
    }

    /// Whether the draft at `old` is the same task's, now known as `new`: the
    /// same task with another target, or an untagged task that left the file
    /// as `new`'s task was newly tagged. A tagged task never becomes another.
    private func carries(_ entry: Entry, from old: CommentDraftID, to new: CommentDraftID) -> Bool {
        if entries[new] != nil { return false }
        guard old.task != new.task else { return true }
        guard let file = file(of: old.task) else { return false }
        return Self.keysAfterTagging(old, entry, in: file).contains { $0.task == new.task }
    }

    /// The editor at `old` is on `kept` now: the other copies `reconcile` made
    /// are judged as drafts with no editor on screen.
    private func settleCopies(of old: CommentDraftID, keptBy kept: CommentDraftID) {
        guard let (keys, before) = movedTogether.removeValue(forKey: old), keys.contains(kept),
              let file = file(of: kept.task) else { return }
        for key in keys where key != kept && onScreen[key] == nil && entries[key] != nil {
            let identity = key.task.task
            let done = file.tasks(identity).allSatisfy(\.done)
            if !file.canOpen(key) || (done && !before.wasDone) || (file.isArchived(identity) && !before.wasArchived) {
                discard(key)
            }
        }
    }

    /// Puts the draft under each of `new`, with the write it may be in: an
    /// editor there sees that write, and `send` finds the draft when it lands.
    private func moveDraft(from old: CommentDraftID, to new: [CommentDraftID]) {
        let entry = entries.removeValue(forKey: old)
        for key in new {
            if let entry { entries[key] = entry }
            if let state = sends[old], state.inFlight { sends[key] = state }
            syncMark(key.task)
        }
        // A write under way finds its keys by this state (`send`); one that
        // isn't has nothing left at the old key.
        if sends[old]?.inFlight != true, onScreen[old] == nil { sends[old] = nil }
        syncMark(old.task)
    }

    // MARK: Writing

    /// The write state an editor for `key` shows and waits on.
    func sendState(for key: CommentDraftID) -> CommentSendState {
        if let state = sends[key] { return state }
        let state = CommentSendState()
        sends[key] = state
        return state
    }

    /// Runs `write` unless one for `key` is already on its way; drops the kept
    /// draft once it lands. Returns whether it landed (false, too, when one was
    /// already going).
    ///
    /// The draft is dropped wherever it is by then: its task may have got a tag
    /// meanwhile. A new comment whose text has changed since stays: it was not
    /// sent. (An edit's editor closes when its Save lands, so its draft goes.)
    ///
    /// `write` takes no arguments, like `CommentListView.Write`: built with
    /// Xcode 26.3, an async handler given the index received 0 (#1084).
    func send(for key: CommentDraftID, through write: @MainActor () async -> Bool) async -> Bool {
        let state = sendState(for: key)
        guard !state.inFlight else { return false }
        state.inFlight = true
        state.sent = entries[key]?.text
        let landed = await write()
        state.inFlight = false
        let keys = Set(sends.filter { $0.value === state }.keys).union([key])
        if landed {
            for key in keys where key.target != .new || entries[key]?.text == state.sent { discard(key) }
            state.landed += 1
        }
        // Drafts that shared this write each have their own from here on.
        if keys.count > 1 { keys.forEach { sends[$0] = CommentSendState(after: state) } }
        return landed
    }

    /// Drop the draft: Cancel, or the write landed.
    func discard(_ key: CommentDraftID) {
        guard entries.removeValue(forKey: key) != nil else { return }
        syncMark(key.task)
    }

    /// Whether the task holds a draft its card can open again.
    func hasDraft(_ task: CommentDraftTaskKey) -> Bool {
        entries.keys.contains { $0.task == task && !stranded.contains($0) }
    }

    /// The mark a card reads for its Draft marker. Made on first ask and kept,
    /// so a card holding one never misses a change.
    func mark(for task: CommentDraftTaskKey) -> CommentDraftMark {
        if let mark = marks[task] { return mark }
        let mark = CommentDraftMark()
        mark.isDrafted = hasDraft(task)
        marks[task] = mark
        return mark
    }

    // MARK: Following the file

    /// Bring the drafts for `day` in line with its file as just parsed, by the
    /// rules above. Call it before the page shows the new file, so that the
    /// editors on screen are those the change happened under. Returns the keys
    /// of the dropped drafts.
    @discardableResult
    func reconcile(day: String, sections: [ActionSection]) -> [CommentDraftID] {
        let file = ParsedDay(day: day, sections: sections)
        parsed = file
        movedTogether = [:]

        // Drafts moved to a new tag whose editor is on screen under the old key
        // until the card redraws.
        var openElsewhere: Set<CommentDraftID> = []
        // Left with their editor, to move when it redraws (`editorMoved`):
        // the newly tagged task is this one, not a namesake.
        var movesLater: Set<CommentDraftID> = []
        for (old, entry) in entries where old.task.day == day {
            let new = Self.keysAfterTagging(old, entry, in: file).filter { entries[$0] == nil }
            guard !new.isEmpty else { continue }
            let open = onScreen[old] != nil
            // Open with nothing to open again: it stays with its editor.
            if open, !new.allSatisfy(file.canOpen) {
                movesLater.insert(old)
                continue
            }
            if open { openElsewhere.formUnion(new) }
            if open, new.count > 1 { movedTogether[old] = (new, entry) }
            moveDraft(from: old, to: new)
        }

        var dropped: [CommentDraftID] = []
        var touched: Set<CommentDraftTaskKey> = []
        for key in Set(entries.keys).union(onScreen.keys) where key.task.day == day {
            touched.insert(key.task)
            let identity = key.task.task
            let canOpen = file.canOpen(key)
            // One still open keeps a draft its namesakes share.
            let done = file.tasks(identity).allSatisfy(\.done)
            let archived = file.isArchived(identity)
            if onScreen[key] != nil || openElsewhere.contains(key) {
                if canOpen { stranded.remove(key) } else { stranded.insert(key) }
            } else if let entry = entries[key],
                      !canOpen || (done && !entry.wasDone) || (archived && !entry.wasArchived) {
                entries[key] = nil
                dropped.append(key)
                continue
            }
            entries[key]?.wasDone = done
            entries[key]?.wasArchived = archived
            if !movesLater.contains(key) { entries[key]?.namesakes = file.tagged[identity] ?? [] }
        }
        touched.forEach(syncMark)
        // Marks and send states are made per card drawn; keep only those a
        // card of this file, an open editor or a kept draft still needs.
        marks = marks.filter { task, _ in
            entries.keys.contains { $0.task == task }
                || (task.day == day && !file.tasks(task.task).isEmpty)
        }
        sends = sends.filter { key, state in state.inFlight || entries[key] != nil || onScreen[key] != nil }
        return dropped
    }

    /// The new key of a draft whose untagged task is gone from the file while
    /// one with the same subject is newly tagged: the same task, given its tag.
    /// A run's end tags the items that lack one. Several when it tagged
    /// namesakes, which shared the draft.
    private static func keysAfterTagging(_ key: CommentDraftID, _ entry: Entry, in file: ParsedDay) -> [CommentDraftID] {
        guard file.tasks(key.task.task).isEmpty else { return [] }
        return file.tagged[key.task.task, default: []].subtracting(entry.namesakes).map {
            CommentDraftID(task: CommentDraftTaskKey(day: key.task.day, identity: $0), target: key.target)
        }
    }

    /// Whether `task`'s card, opened now, offers the box a draft for `target`
    /// was typed in.
    private static func offers(_ target: CommentDraftTarget, on task: ActionTask) -> Bool {
        // A sub-task is a light row without a comment box.
        guard task.indentLevel == 0, TaskCardView.canComment(task) else { return false }
        guard case .edit(let id, let copies) = target else { return true }
        let rows = CommentListView.rows(for: task.comments)
        return rows.count { $0.id.content == id.content } == copies
            && rows.contains { $0.id == id && $0.index != nil }
    }

    // MARK: Quitting

    /// The subjects of tasks holding a draft, sorted and once each, for the
    /// quit prompt. Also those whose box can't be opened again: such a draft is
    /// in an editor on screen, and Keep Editing goes back to it.
    var unsavedTaskNames: [String] {
        Array(Set(entries.values.map(\.label))).sorted()
    }

    private func syncMark(_ task: CommentDraftTaskKey) {
        guard let mark = marks[task] else { return }
        let has = hasDraft(task)
        if mark.isDrafted != has { mark.isDrafted = has }
    }

    nonisolated static func isEmpty(_ text: String, for target: CommentDraftTarget) -> Bool {
        if text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty { return true }
        if case .edit(let id, _) = target { return text == id.content.text }
        return false
    }
}

extension View {
    /// Says that this comment editor, while it is on screen, is where the
    /// draft for `key` is. Nil keeps no draft.
    ///
    /// When `key` changes, `reload` gets the store's text for the new key once
    /// the store has moved the draft or kept it apart (`editorMoved`): the
    /// editor shows what is kept for the task it is on now, never text left
    /// from another one.
    func keepsDraft(_ key: CommentDraftID?, in store: CommentDraftStore?,
                    reload: @escaping (String?) -> Void = { _ in }) -> some View {
        modifier(DraftEditorOnScreen(key: key, store: store, reload: reload))
    }
}

private struct DraftEditorOnScreen: ViewModifier {
    let key: CommentDraftID?
    let store: CommentDraftStore?
    let reload: (String?) -> Void
    /// The key the store was told: what it has to hear again on the way out.
    @State private var told: CommentDraftID?

    func body(content: Content) -> some View {
        content
            .onAppear {
                guard let store, let key else { return }
                told = key
                store.editorOpened(key)
            }
            .onDisappear {
                if let told { store?.editorClosed(told) }
                told = nil
            }
            .onChange(of: key) { _, new in
                guard let store, let old = told, let new else { return }
                told = new
                store.editorMoved(from: old, to: new)
                reload(store.text(for: new))
            }
    }
}
