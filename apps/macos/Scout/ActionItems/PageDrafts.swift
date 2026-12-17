import SwiftUI

/// What was typed on a page of the Daily Briefing's stack and not sent yet, kept outside the page. Only the
/// page on top is drawn (`.id(top)`), so a page under another one is thrown away and drawn again on Back; its
/// boxes start from here. Keyed by route and field, so any page can keep a draft, not only an action item's.
///
/// Not observed: a box keeps its own text while it is up and writes each change here, and reads it back only
/// when it is made. Nothing redraws on a keystroke.
///
/// A draft lives only while its page is on the stack: one left by Back, a crumb or the list is dropped
/// (`prune(keeping:)`, on each stack change), so it never comes back on a later visit or another day, and a
/// comment whose write lands after its page went is not back in the box.
@MainActor
final class PageDrafts {
    enum Field: Hashable {
        case comment
        /// The answer written on a question's page.
        case answer
    }

    struct Key: Hashable {
        let route: BriefingRoute
        let field: Field
    }

    private var texts: [Key: String] = [:]

    func text(_ field: Field, on route: BriefingRoute) -> String {
        texts[Key(route: route, field: field)] ?? ""
    }

    /// Empty text forgets the draft.
    func set(_ text: String, _ field: Field, on route: BriefingRoute) {
        let key = Key(route: route, field: field)
        if text.isEmpty { texts[key] = nil } else { texts[key] = text }
    }

    /// The page's drafts follow it to its new route (an untagged action item's key after its own Reopen).
    func move(from old: BriefingRoute, to new: BriefingRoute) {
        guard old != new else { return }
        for key in texts.keys where key.route == old {
            texts[Key(route: new, field: key.field)] = texts.removeValue(forKey: key)
        }
    }

    /// After a stack change: a page that kept its id under a new route (a meeting re-normalised to its file's
    /// path) keeps its drafts; a page that left the stack takes its drafts with it.
    func follow(from old: BriefingStack, to new: BriefingStack) {
        let oldRoutes = Dictionary(zip(old.pageIDs, old.path), uniquingKeysWith: { first, _ in first })
        for (id, route) in zip(new.pageIDs, new.path) {
            if let was = oldRoutes[id], was != route { move(from: was, to: route) }
        }
        prune(keeping: new.path)
    }

    /// Drops every draft whose route is not in `routes`, the stack's path.
    func prune(keeping routes: some Sequence<BriefingRoute>) {
        let kept = Set(routes)
        texts = texts.filter { kept.contains($0.key.route) }
    }

    /// A binding a box reads once, when it is made, and writes on every change.
    func binding(_ field: Field, on route: BriefingRoute) -> Binding<String> {
        Binding(get: { self.text(field, on: route) }, set: { self.set($0, field, on: route) })
    }
}
