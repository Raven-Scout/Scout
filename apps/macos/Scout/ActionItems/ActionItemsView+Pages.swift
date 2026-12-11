import AppKit
import SwiftUI

/// The pages the Daily Briefing opens over its list (`BriefingStack`): drawing the one on top, and handing
/// the keys between a page and the list.
extension ActionItemsView {
    /// The page for `route`, over the list. An action item is found again by its key on every body pass
    /// (cheap, and it follows each reparse); a note opens as the read-only note page, a meeting as its
    /// meeting page; the digest page draws only its frame until the day's file is read.
    @ViewBuilder
    func page(for route: BriefingRoute) -> some View {
        let sections: [ActionSection]? = {
            if case .loaded(let doc) = docService.state { return doc.sections } else { return nil }
        }()
        // A meeting's crumbs tell today's from another day's, by its file's date.
        let calendar = Calendar.current
        let today = ActionItemsDay.stem(for: now(), timeZone: calendar.timeZone)
        // The action item on top is looked up once, for its crumb and its page.
        let topKey: ActionItemKey? = { if case .item(let key) = route { return key } else { return nil } }()
        let topFound = topKey.flatMap { key in sections.flatMap(key.find(in:)) }
        let crumbs = BriefingBreadcrumb.crumbs(
            stack.path, today: today,
            dayLabel: { BriefingBreadcrumb.meetingDay($0, calendar: calendar, locale: locale) }
        ) { key in
            guard let found = key == topKey ? topFound : sections.flatMap(key.find(in:)) else { return nil }
            return (found.section.title, found.task.plainSubject)
        }
        switch route {
        case .item(let key):
            let found = topFound
            // The pager walks the List's rows: over the Board that order means nothing.
            let pager = stack.showsPager && viewMode == .list
                ? found.flatMap { BriefingPager.position(of: $0.task.id, in: navigableRows.map(\.id)) } : nil
            if let found {
                ActionItemPage(
                    task: found.task, section: found.section, displayedDate: displayedDate, today: now(),
                    scoutDirectory: scoutDirectory, actionItemsDirectory: actionItemsDirectory,
                    crumbs: crumbs, pager: pager,
                    onOp: { op in try await submitFromPage(op, key: key) },
                    onBack: { stack.back() }, onCrumb: crumbTapped, onPage: pageTo,
                    openNote: openNote,
                    openCrossRef: openCrossRef,
                    openOnToday: { displayedDate = now() },
                    fields: display.fields, reloadKey: docService.revision,
                    commentDraft: drafts.binding(.comment, on: route),
                    promptDraft: drafts.binding(.agentPrompt, on: route))
            } else {
                MissingActionItemPage(
                    crumbs: crumbs,
                    line: sections == nil ? nil : Self.missingLine(key, displayed: displayedDate, today: now()),
                    onBack: { stack.back() }, onCrumb: crumbTapped,
                    // It replaces the action item's page under the same stack id when a run takes the action
                    // item out: no stack change hands the keys over, so the page slot's holder takes them here.
                    holdKeys: { pageSlotHolder.take() })
            }
        case .note(let target):
            notePage(target: target, crumbs: crumbs)
        case .meeting(let meeting):
            MeetingPage(ref: meeting, pageID: stack.topID ?? 0, editors: meetingEditors,
                        scoutDirectory: scoutDirectory, today: today, crumbs: crumbs,
                        railRows: Self.meetingRows(sections),
                        onBack: { stack.back() }, onCrumb: crumbTapped, openNote: openNote,
                        openInKnowledgeBase: { [openKBNote] in openKBNote?($0) },
                        onFound: { path in
                            // Its file appeared: the page moves onto the file's path, keeping its id and drafts.
                            guard let depth = stack.path.firstIndex(of: route) else { return }
                            stack.renormalise(meetingAt: depth, to: path)
                        })
        case .digest:
            // From this pass's sections, never the rail's copy, which is refreshed a turn after the document.
            let input = DigestPageInput(sections: sections)
            DigestPage(content: input.content, loaded: input.loaded, day: displayedDate, time: input.time,
                       crumbs: crumbs,
                       onBack: { stack.back() }, onCrumb: crumbTapped, openNote: openNote,
                       openPage: openPage)
        }
    }

    /// The read-only note page for `target`.
    private func notePage(target: String, crumbs: [BriefingBreadcrumb.Crumb]) -> some View {
        BriefingNotePage(target: target,
                         scoutDirectory: scoutDirectory, crumbs: crumbs,
                         onBack: { stack.back() }, onCrumb: crumbTapped, openNote: openNote,
                         openInKnowledgeBase: { [openKBNote] in openKBNote?($0) },
                         onReaderEscape: { [pageSlotHolder] in
                             // The key came before this message: WebKit hands it round again soon.
                             pageSlotHolder.changeFollowsAnEarlierKey()
                             stack.back()
                         })
    }

    /// The shown day's meeting rows (Time | Meeting | Prep | Status tables), for a meeting page's Status.
    nonisolated static func meetingRows(_ sections: [ActionSection]?) -> [MeetingRow] {
        guard let sections, let meetings = BriefingLayout.railSections(sections).meetings else { return [] }
        return meetings.tables.flatMap { MeetingRow.rows(from: $0) ?? [] }
    }

    /// What a page says when its key finds no action item: on today "#XI7391 is not in today's file." (an
    /// earlier day's page opened on today, say), on another day that it has left that day's file.
    static func missingLine(_ key: ActionItemKey, displayed: Date, today: Date,
                            calendar: Calendar = .current) -> String {
        guard calendar.isDate(displayed, inSameDayAs: today) else {
            return "This action item is no longer in this day's file."
        }
        return key.tag.map { "#\($0) is not in today's file." } ?? "This action item is not in today's file."
    }

    /// A cross-ref (`#TAG`), on a row or on a page: the page of the action item with that tag anywhere in the
    /// shown day (Done and archive groups included), over whatever shows, so Back returns there; a toast
    /// when the day has none.
    func openCrossRef(_ tag: String) {
        guard case .loaded(let doc) = docService.state else { return }
        guard let key = ActionItemKey.tagged(tag, in: doc.sections) else {
            writes.showToast("#\(tag) isn't in this day's file.")
            return
        }
        push(.item(key))
    }

    /// Every note link opened from the Daily Briefing (linked notes, note references, inline wikilinks, digest
    /// rows, links inside a note page): a link to another action item's context note opens that action item's
    /// page when the shown day has it, anything else the note page (`BriefingLinkRoute`).
    /// On an action item page, a link to its own context note opens the note page.
    func openNote(_ target: String) {
        let sections: [ActionSection] = {
            if case .loaded(let doc) = docService.state { return doc.sections } else { return [] }
        }()
        let current: ActionItemKey? = { if case .item(let key)? = stack.top { return key } else { return nil } }()
        push(BriefingLinkRoute.route(for: target, in: sections, onPageOf: current,
                                     resolveMeeting: Self.meetingResolver(scoutDirectory)))
    }

    /// Opens `route` over the current page. An action item key that finds the action item on top already
    /// opens nothing; a meeting is opened under its file's path, and one already on the stack is gone back to
    /// (`BriefingStack.push`: a few file checks for a meeting not resolved yet, only on a click).
    func push(_ route: BriefingRoute) {
        let sections: [ActionSection]? = {
            if case .loaded(let doc) = docService.state { return doc.sections } else { return nil }
        }()
        stack.push(route, resolve: { key in sections.flatMap(key.find(in:))?.task.id },
                   resolveMeeting: Self.meetingResolver(scoutDirectory))
    }

    /// A meeting link's vault-relative path in this vault (`MeetingsCatalog.resolve`): a few file checks.
    nonisolated static func meetingResolver(_ scoutDirectory: URL) -> (String) -> String? {
        { MeetingsCatalog.resolve($0, scoutDirectory: scoutDirectory) }
    }

    /// The page's write, through the shared write path. A Done or a Snooze that landed closes the pages, back
    /// to the List or the Board they were opened over (the prototype's `act()`); the Undo toast says what
    /// happened. After its own Reopen of an untagged action item the key is made again from the reparsed day
    /// (`ActionItemKey.toggled(in:)`), so the page stays on it; when that can't be told, the key stays, and the
    /// page shows what it finds.
    ///
    /// The action item's place among the list's rows before the write is kept (`leftRow`), so the cursor
    /// lands on the row now in its place when Done took it off the list.
    private func submitFromPage(_ op: WriteOp, key: ActionItemKey) async throws {
        let place: Int? = {
            // Only the List has a cursor for Back to put back.
            guard viewMode == .list, case .loaded(let doc) = docService.state,
                  let found = key.find(in: doc.sections) else { return nil }
            return navigableRows.firstIndex { $0.id == found.task.id }
        }()
        // Noted before the write, so a write that throws after the file changed still leaves it.
        leftRow = place.map { LeftRow(key: key, place: $0) }
        // The page that sent it, by its identity on the stack: the same route opened again is another page.
        let page = stack.topID
        try await writes.submit(op)
        if Self.closesPages(after: op) {
            // Only once it landed: a Done or Snooze that failed closes nothing, and Back finds the row. One that
            // landed sends the cursor to the row now in its place, never back onto it.
            if leftRow?.key == key { leftRow?.closed = true }
            // Only while this page is still the one shown: a note opened during the write stays.
            if stack.topID == page { stack.popToList() }
            return
        }
        guard case .reopen = op else { return }
        guard case .loaded(let doc) = docService.state, stack.top == .item(key),
              let next = key.toggled(in: doc.sections), next != key else { return }
        follow(key, to: next)
        if let place { leftRow = LeftRow(key: next, place: place) }
    }

    /// An untagged action item's page whose key no longer finds it, after a reparse: when the day plainly
    /// shows the same action item done or reopened (⌘Z after the page's Reopen, a Done from elsewhere),
    /// the page follows it (`ActionItemKey.toggled(in:)`), as the page's own write does.
    func followToggledPage() {
        guard case .item(let key)? = stack.top, key.tag == nil, case .loaded(let doc) = docService.state,
              key.find(in: doc.sections) == nil,
              let next = key.toggled(in: doc.sections), next != key else { return }
        follow(key, to: next)
    }

    /// The page on top shows `next` now, the same action item as `key`: the drawn page and its drafts stay.
    private func follow(_ key: ActionItemKey, to next: ActionItemKey) {
        stack.replaceTop(.item(next), samePage: true)
        drafts.move(from: .item(key), to: .item(next))
    }

    /// Whether a write from an action item page that landed closes the pages: Done and Snooze, which take
    /// the action item off the list, as the prototype's `act()` closes its page. A Reopen or a comment stays.
    nonisolated static func closesPages(after op: WriteOp) -> Bool {
        switch op {
        case .markDone, .snooze: return true
        case .reopen, .addComment, .editComment, .deleteComment: return false
        }
    }

    private func crumbTapped(_ target: BriefingBreadcrumb.Crumb.Target) {
        switch target {
        case .list: stack.popToList()
        case .depth(let depth): stack.back(to: depth)
        }
    }

    private func pageTo(_ id: UUID) {
        guard case .loaded(let doc) = docService.state,
              let task = doc.sections.flatMap(\.tasks).first(where: { $0.id == id }) else { return }
        stack.replaceTop(.item(ActionItemKey(task, in: doc.sections)))
    }

    /// A page opened: the page's own container takes the keys a turn later, once its focus sink is in the
    /// window. Until then the list keeps them, if it has them, and goes Back on Esc, so an Esc right after
    /// Return is never lost; nothing else on the list answers a key under a page (`listOwnsKeys`). A page
    /// that replaces another (a note opened from a page, the pager, Back to the page under it) takes them
    /// from the page slot's holder, which gets them now, as the old page goes, and goes Back on Esc too. The
    /// last one closed: the cursor goes to the row of the action item last shown, paged in and scrolled to,
    /// and the list takes the keys back. Over the Board, none of that: its cards have no cursor, and the
    /// List keeps its folds, windows and cursor for when it shows again.
    func stackChanged(from old: BriefingStack, to new: BriefingStack) {
        // A page that left the stack takes its drafts with it; one re-normalised in place keeps them.
        drafts.follow(from: old, to: new)
        // A meeting page that left the stack has its file saved, then its editor dropped.
        meetingEditors.keep(pages: new.pageIDs)
        if new.top != nil {
            if BriefingStack.handsKeysToHolder(from: old, to: new) { pageSlotHolder.take() }
            return
        }
        guard old.top != nil, viewMode == .list else { return }
        let lastItem = old.path.reversed().lazy.compactMap { route -> ActionItemKey? in
            if case .item(let key) = route { return key } else { return nil }
        }.first
        if let lastItem { putCursor(on: lastItem) }
        // A turn later: the list is enabled again only once this update lands.
        DispatchQueue.main.async { listFocused = true }
    }

    /// Makes the row of `key`'s action item the cursor row, paging it in first when its section's window
    /// has not built it, and scrolls to it. An action item whose page Done or Snooze closed leaves the cursor
    /// on the row now in its place, whether or not it is still drawn (`BriefingBackCursor`).
    private func putCursor(on key: ActionItemKey) {
        guard case .loaded(let doc) = docService.state else { return }
        let found = key.find(in: doc.sections)
        let left = leftRow?.key == key ? leftRow : nil
        leftRow = nil
        // A row its page closed is not paged in or unfolded to be found: the cursor goes past it.
        if left?.closed != true, let found, !navigableRows.contains(where: { $0.id == found.task.id }),
           let target = ActionItemsLayout.revealTarget(in: listSections(doc), subject: found.task.matchableSubject,
                                                       shortPrefix: found.task.shortPrefix) {
            folding.open(target.section)
            windows[target.section, default: TaskWindow()].reveal(target.index)
            reconcileCursor()
        }
        guard let row = BriefingBackCursor.row(for: found?.task.id, place: left?.place, in: navigableRows.map(\.id),
                                               closed: left?.closed ?? false)
        else { return }
        cursorTaskID = row
        pendingScrollID = row
    }

    /// An action item a page wrote to, and its index among the list's rows just before the write.
    struct LeftRow: Equatable {
        let key: ActionItemKey
        let place: Int
        /// Done or Snooze closed its page: its own row does not take the cursor back.
        var closed = false
    }
}

/// The page of an action item the day no longer holds (a run took it out, or an earlier day's page opened
/// on today): what happened, under its breadcrumb, and Esc as Back, as on every page.
private struct MissingActionItemPage: View {
    let crumbs: [BriefingBreadcrumb.Crumb]
    /// Nil until the day's file is read.
    let line: String?
    let onBack: () -> Void
    let onCrumb: (BriefingBreadcrumb.Crumb.Target) -> Void
    /// Gives the page slot's holder the keys until this page takes them, a turn after it appears.
    let holdKeys: () -> Void

    @FocusState private var pageFocused: Bool
    @State private var keysByTab = false

    var body: some View {
        BriefingPageFrame(crumbs: crumbs, pager: nil, onBack: onBack, onCrumb: onCrumb, onPage: { _ in }) {
            if let line {
                Text(line)
                    .dsFont(.headline, .serif)
                    .foregroundStyle(DS.Ink.p2)
                    .padding(.horizontal, 40)
                    .padding(.top, 28)
            }
        }
        .readOnlyPageKeys($pageFocused, byTab: $keysByTab, onBack: onBack)
        .onAppear(perform: holdKeys)
    }
}

/// The page slot's key holder: an AppKit view behind the page slot that code alone gives the keys to (not a
/// Tab stop, no clicks, hidden from VoiceOver). A page that replaces another is a new view (`.id(top)`) and
/// takes the keys a turn after it appears; the old page's sink is gone at once, so until then the keys would
/// sit on the window and an Esc would be lost. `stackChanged` gives them to this view instead, as the change
/// lands, and it goes Back on Esc. The new page takes the keys from it as it does from anything.
///
/// Only an Esc pressed after the event that changed the page goes Back: the Esc that closed a page can come
/// round again once the page is gone (WebKit hands a key the reader did not use back up the chain a moment
/// later), and it must not close the page under it too. An Esc the reader pressed after that event, queued
/// while the new page rendered, still goes Back, even if it was pressed before the holder took the keys.
///
/// AppKit, not a `dsFocusContainer`: its sink would be a Tab stop on the list and every page, and `take()`
/// must give the keys during the update that removes the old page.
struct PageSlotHolder: NSViewRepresentable {
    /// Where the view is, for `stackChanged`.
    @MainActor final class Box {
        fileprivate weak var view: HolderView?

        /// Gives the holder the keys, now, noting when the event that changed the page happened (the latest
        /// noted so far: the events' clock only moves on).
        func take() {
            guard let view, let window = view.window else { return }
            view.changedAt = max(view.changedAt,
                                 NSApp.currentEvent?.timestamp ?? ProcessInfo.processInfo.systemUptime)
            window.makeFirstResponder(view)
        }

        /// The coming page change answers a key pressed before now that did not reach AppKit as the current
        /// event (the rendered note's Esc, passed on by its bridge): every key up to now is that one.
        func changeFollowsAnEarlierKey() {
            guard let view else { return }
            view.changedAt = max(view.changedAt, ProcessInfo.processInfo.systemUptime)
        }
    }

    let holder: Box
    let onEscape: () -> Void

    func makeNSView(context: Context) -> HolderView {
        let view = HolderView()
        view.onEscape = onEscape
        holder.view = view
        return view
    }

    func updateNSView(_ view: HolderView, context: Context) {
        view.onEscape = onEscape
        holder.view = view
    }

    final class HolderView: NSView {
        var onEscape: () -> Void = {}
        /// When the event that changed the page last happened, on the events' clock (seconds since boot).
        var changedAt: TimeInterval = 0

        /// Whether a key-down is an Esc pressed after the event that changed the page. That event itself (the
        /// Esc that closed the last page, handed round again) is not one.
        nonisolated static func goesBack(keyCode: UInt16, modifiers: NSEvent.ModifierFlags, pressedAt: TimeInterval,
                                         changedAt: TimeInterval) -> Bool {
            let modifiers = modifiers.intersection(.deviceIndependentFlagsMask)
                .subtracting([.capsLock, .numericPad, .function])
            return keyCode == 53 && modifiers.isEmpty && pressedAt > changedAt
        }

        override var acceptsFirstResponder: Bool { true }
        override var canBecomeKeyView: Bool { false }
        override var focusRingType: NSFocusRingType {
            get { .none }
            set {}
        }
        override func hitTest(_ point: NSPoint) -> NSView? { nil }
        override func isAccessibilityElement() -> Bool { false }

        override func keyDown(with event: NSEvent) {
            if Self.goesBack(keyCode: event.keyCode, modifiers: event.modifierFlags, pressedAt: event.timestamp,
                             changedAt: changedAt) {
                onEscape()
            } else {
                super.keyDown(with: event)
            }
        }
    }
}
