import SwiftUI

/// What every page stack draws and keeps the same way, the Daily Briefing's (`ActionItemsView`) and Meetings'
/// (`MeetingsView`): a meeting file's page, a note's read-only page, a crumb's way back, and what a stack change
/// does to the drafts, the meeting editors and the keys its pages hold.
@MainActor
struct BriefingStackPages {
    let stack: Binding<BriefingStack>
    let scoutDirectory: URL
    /// Each meeting page's file editor, kept while its page is on the stack.
    let editors: MeetingEditors
    /// Holds the keys between one page and the next (`stackChanged`).
    let holder: PageSlotHolder.Box
    /// Opens a link over the page on top.
    let openNote: (String) -> Void
    /// The window's: opens a note on the Knowledge Base page.
    let openKBNote: StableAction<String>?

    /// The title of the meeting file the page at `depth` has read, for its crumb; nil before it has read it.
    func meetingTitle(at depth: Int) -> String? {
        let ids = stack.wrappedValue.pageIDs
        guard ids.indices.contains(depth) else { return nil }
        return editors.editor(for: ids[depth])?.file.title
    }

    /// A crumb was clicked: back to the list, or to the page at its depth.
    func crumb(_ target: BriefingBreadcrumb.Crumb.Target) {
        switch target {
        case .list: stack.wrappedValue.popToList()
        case .depth(let depth): stack.wrappedValue.back(to: depth)
        }
    }

    /// The meeting page for `ref`, the route `route` on the stack. `railRows`: the shown day's meeting rows,
    /// for its Status.
    func meetingPage(_ ref: MeetingRef, route: BriefingRoute, today: String, crumbs: [BriefingBreadcrumb.Crumb],
                     railRows: [MeetingRow]) -> some View {
        let pageID = stack.wrappedValue.topID ?? 0
        return MeetingPage(ref: ref, pageID: pageID, editors: editors,
                           scoutDirectory: scoutDirectory, today: today, crumbs: crumbs, railRows: railRows,
                           onBack: { stack.wrappedValue.back() }, onCrumb: crumb, openNote: openNote,
                           openInKnowledgeBase: { [openKBNote] in openKBNote?($0) },
                           onFound: { [stack] path in
                               // Its file appeared: the page moves onto the file's path, keeping its id and drafts.
                               guard let depth = stack.wrappedValue.path.firstIndex(of: route) else { return }
                               stack.wrappedValue.renormalise(meetingAt: depth, to: path)
                           })
            // Resolve the title only for a reader of the preference. The stack that owns the
            // catalog load must not observe another editor property on behalf of Ask.
            .transformPreference(AskContextPreference.self) { [editors] context in
                guard ref.isResolved else { return }
                let title = editors.editor(for: pageID)?.file.title ?? ref.name
                context = .meeting(title: title, path: ref.target)
            }
    }

    /// The read-only note page for `target`.
    func notePage(_ target: String, crumbs: [BriefingBreadcrumb.Crumb]) -> some View {
        BriefingNotePage(target: target,
                         scoutDirectory: scoutDirectory, crumbs: crumbs,
                         onBack: { stack.wrappedValue.back() }, onCrumb: crumb, openNote: openNote,
                         openInKnowledgeBase: { [openKBNote] in openKBNote?($0) },
                         onReaderEscape: { [holder, stack] in
                             // The key came before this message: WebKit hands it round again soon.
                             holder.changeFollowsAnEarlierKey()
                             stack.wrappedValue.back()
                         })
    }

    /// The view holding the stack went for good (a sidebar switch): every meeting page's editor is let go of as
    /// when its page leaves the stack, its text saved and a save that fails told (`MeetingEditors.keep`). The
    /// returned task ends when the saves have.
    @discardableResult
    static func stackGone(editors: MeetingEditors) -> Task<Void, Never> {
        editors.keep(pages: [])
    }

    /// After a stack change: a page that left the stack takes its drafts with it (one re-normalised in place
    /// keeps them), a meeting page that left has its file saved and its editor dropped, and a page that
    /// replaced another has the page slot's holder take the keys until it does. True while a page shows.
    @discardableResult
    static func stackChanged(from old: BriefingStack, to new: BriefingStack, drafts: PageDrafts,
                             editors: MeetingEditors, holder: PageSlotHolder.Box) -> Bool {
        drafts.follow(from: old, to: new)
        editors.keep(pages: new.pageIDs)
        guard new.top != nil else { return false }
        if BriefingStack.handsKeysToHolder(from: old, to: new) { holder.take() }
        return true
    }
}
