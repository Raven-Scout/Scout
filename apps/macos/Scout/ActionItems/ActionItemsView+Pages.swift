import SwiftUI

/// The pages the Daily Briefing opens over its list (`BriefingStack`): drawing the one on top, and handing
/// the keys between a page and the list.
extension ActionItemsView {
    /// The page for `route`, over the list. An action item is found again by its key on every body pass
    /// (cheap, and it follows each reparse); the note, prep and digest pages draw only their frame until
    /// their content lands.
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
            frame(crumbs, pager: pager) {
                if let found {
                    Text(found.task.plainSubject)
                        .dsFont(.display, .serif, weight: .medium)
                        .foregroundStyle(DS.Ink.p1)
                        .fixedSize(horizontal: false, vertical: true)
                        .frame(maxWidth: 900, alignment: .leading)
                        .padding(.horizontal, 40)
                        .padding(.top, 24)
                        .padding(.bottom, 16)
                } else if sections != nil {
                    Text("This action item is no longer in this day's file.")
                        .dsFont(.headline, .serif)
                        .foregroundStyle(DS.Ink.p2)
                        .padding(.horizontal, 40)
                        .padding(.top, 28)
                }
            }
        case .note, .prep, .digest:
            frame(crumbs, pager: nil) { EmptyView() }
        }
    }

    private func frame<Content: View>(_ crumbs: [BriefingBreadcrumb.Crumb], pager: BriefingPager.Position?,
                                      @ViewBuilder content: () -> Content) -> some View {
        BriefingPageFrame(
            crumbs: crumbs, pager: pager,
            onBack: { stack.back() },
            onCrumb: { target in
                switch target {
                case .list: stack.popToList()
                case .depth(let depth): stack.back(to: depth)
                }
            },
            onPage: { id in
                guard case .loaded(let doc) = docService.state,
                      let task = doc.sections.flatMap(\.tasks).first(where: { $0.id == id }) else { return }
                stack.replaceTop(.item(ActionItemKey(task, in: doc.sections)))
            },
            content: content)
    }

    /// A page opened: the list lets go of the keys (the page's own container takes them). The last one
    /// closed: the cursor goes to the row of the action item last shown, paged in and scrolled to, and the
    /// list takes the keys back.
    func stackChanged(from old: BriefingStack, to new: BriefingStack) {
        if new.top != nil {
            listFocused = false
            return
        }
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
