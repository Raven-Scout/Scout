import SwiftUI

/// The pages the Daily Briefing opens over its list (`BriefingStack`): drawing the one on top, and handing
/// the keys between a page and the list.
extension ActionItemsView {
    /// The page for `route`, over the list. An action item is found again by its key on every body pass
    /// (cheap, and it follows each reparse); a note and a prep note open as the read-only note page; the
    /// digest page draws only its frame until the day's file is read.
    @ViewBuilder
    func page(for route: BriefingRoute) -> some View {
        let sections: [ActionSection]? = {
            if case .loaded(let doc) = docService.state { return doc.sections } else { return nil }
        }()
        let crumbs = BriefingBreadcrumb.crumbs(stack.path) { key in
            guard let found = sections.flatMap(key.find(in:)) else { return nil }
            return (found.section.title, found.task.plainSubject)
        }
        switch route {
        case .item(let key):
            let found = sections.flatMap(key.find(in:))
            let pager = stack.showsPager
                ? found.flatMap { BriefingPager.position(of: $0.task.id, in: navigableRows.map(\.id)) } : nil
            if let found {
                ActionItemPage(
                    task: found.task, section: found.section, displayedDate: displayedDate, today: now(),
                    scoutDirectory: scoutDirectory, actionItemsDirectory: actionItemsDirectory,
                    crumbs: crumbs, pager: pager,
                    onOp: { op, line in try await submitFromPage(op, line: line, key: key) },
                    onBack: { stack.back() }, onCrumb: crumbTapped, onPage: pageTo,
                    openNote: { push(.note($0)) },
                    openCrossRef: openCrossRef,
                    openOnToday: { displayedDate = now() },
                    fields: display.fields, reloadKey: docService.revision)
            } else {
                frame(crumbs, pager: nil) {
                    if sections != nil {
                        Text(Self.missingLine(key, displayed: displayedDate, today: now()))
                            .dsFont(.headline, .serif)
                            .foregroundStyle(DS.Ink.p2)
                            .padding(.horizontal, 40)
                            .padding(.top, 28)
                    }
                }
            }
        case .note(let target), .prep(let target, _):
            BriefingNotePage(target: target, scoutDirectory: scoutDirectory, crumbs: crumbs,
                             onBack: { stack.back() }, onCrumb: crumbTapped, push: push,
                             openInKnowledgeBase: { [openKBNote] in openKBNote?($0) })
        case .digest:
            DigestPage(content: sections == nil ? nil : railContent.digestContent, loaded: sections != nil,
                       day: displayedDate, time: railContent.digestTime, crumbs: crumbs,
                       onBack: { stack.back() }, onCrumb: crumbTapped, openNote: { push(.note($0)) },
                       openPage: openPage)
        }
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

    /// A cross-ref on a page (`#TAG`): the page of the action item with that tag in the shown day, done or
    /// not; a toast when the day has none.
    func openCrossRef(_ tag: String) {
        guard case .loaded(let doc) = docService.state else { return }
        guard let task = doc.sections.lazy.flatMap(\.tasks).first(where: { $0.shortPrefix?.uppercased() == tag.uppercased() })
        else {
            let onToday = Calendar.current.isDate(displayedDate, inSameDayAs: now())
            writes.showToast("#\(tag) is not in \(onToday ? "today's" : "this day's") file.")
            return
        }
        push(.item(ActionItemKey(task, in: doc.sections)))
    }

    /// Opens `route` over the current page. An action item key that finds the action item on top already
    /// opens nothing (`BriefingStack.push`).
    func push(_ route: BriefingRoute) {
        let sections: [ActionSection]? = {
            if case .loaded(let doc) = docService.state { return doc.sections } else { return nil }
        }()
        stack.push(route) { key in sections.flatMap(key.find(in:))?.task.id }
    }

    /// The page's write, through the shared write path. After its own Done or Reopen of an untagged action
    /// item the key is made again from the reparsed day (`ActionItemKey.toggled(in:)`), so the page stays
    /// on it; when that can't be told, the key stays, and the page shows what it finds.
    private func submitFromPage(_ op: WriteOp, line: Int?, key: ActionItemKey) async throws {
        try await writes.submit(op, lineNumber: line)
        switch op {
        case .markDone, .reopen: break
        default: return
        }
        guard case .loaded(let doc) = docService.state, stack.top == .item(key),
              let next = key.toggled(in: doc.sections), next != key else { return }
        stack.replaceTop(.item(next))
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

    private func frame<Content: View>(_ crumbs: [BriefingBreadcrumb.Crumb], pager: BriefingPager.Position?,
                                      @ViewBuilder content: () -> Content) -> some View {
        BriefingPageFrame(crumbs: crumbs, pager: pager, onBack: { stack.back() }, onCrumb: crumbTapped,
                          onPage: pageTo, content: content)
    }

    /// A page opened: the page's own container takes the keys a turn later, once its focus sink is in the
    /// window. Until then the list keeps them, if it has them, and goes Back on Esc, so an Esc right after
    /// Return is never lost; nothing else on the list answers a key under a page (`listOwnsKeys`). The last
    /// one closed: the cursor goes to the row of the action item last shown, paged in and scrolled to, and
    /// the list takes the keys back.
    func stackChanged(from old: BriefingStack, to new: BriefingStack) {
        if new.top != nil { return }
        guard old.top != nil else { return }
        let lastItem = old.path.reversed().lazy.compactMap { route -> ActionItemKey? in
            if case .item(let key) = route { return key } else { return nil }
        }.first
        if let lastItem { putCursor(on: lastItem) }
        // A turn later: the list is enabled again only once this update lands.
        DispatchQueue.main.async { listFocused = true }
    }

    /// Makes the row of `key`'s action item the cursor row, paging it in first when its section's window
    /// has not built it, and scrolls to it.
    private func putCursor(on key: ActionItemKey) {
        guard case .loaded(let doc) = docService.state, let found = key.find(in: doc.sections) else { return }
        if !navigableRows.contains(where: { $0.id == found.task.id }),
           let target = ActionItemsLayout.revealTarget(in: listSections(doc), subject: found.task.matchableSubject,
                                                       shortPrefix: found.task.shortPrefix) {
            folding.open(target.section)
            windows[target.section, default: TaskWindow()].reveal(target.index)
            reconcileCursor()
        }
        guard navigableRows.contains(where: { $0.id == found.task.id }) else { return }
        cursorTaskID = found.task.id
        pendingScrollID = found.task.id
    }
}
