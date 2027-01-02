import Combine
import Foundation

/// What the Lab's right side shows: the thread chosen in the list (`base`; nil for the
/// findings page) and the pages opened over it from links. Every link clicked in the Lab
/// comes through `follow`, so they all lead to the same place.
///
/// A class, not view state: a note's web page keeps the link handler it was given when it
/// opened, and that handler has to act on the pages as they are at the click.
@MainActor
final class LabReader: ObservableObject {
    /// A click on a link no note answers to: a new number for each click, and the link's name.
    nonisolated struct Missed: Equatable, Sendable {
        let number: Int
        let name: String
    }

    @Published private(set) var base: String?
    @Published private(set) var stack = LabReadingStack()
    /// Set by a click on a link no note answers to by file name. The pane shows its message
    /// until this clears.
    @Published private(set) var missedClick: Missed?
    /// The one click waiting for the note index; a newer one replaces it.
    private(set) var waiting: String?

    private var misses = 0
    private let openInObsidian: @MainActor (String) -> Void

    /// `openInObsidian` opens a link that leads to no page here; by default, as the
    /// Knowledge Base does.
    init(base: String? = nil,
         openInObsidian: @escaping @MainActor (String) -> Void = { LabReader.openAsKnowledgeBase($0) }) {
        self.base = base
        self.openInObsidian = openInObsidian
    }

    /// What a link gets in the Knowledge Base when no note answers to it.
    private static func openAsKnowledgeBase(_ target: String) {
        InlineMarkdownText.openWikilink(target: target, kbHandler: nil, openKBNote: nil)
    }

    /// Shows a thread from the list, or the findings page (nil), with nothing over it.
    /// Choosing the thread already chosen closes what is open over it.
    func choose(_ slug: String?) {
        dropClick()
        stack.clear()
        base = slug
    }

    /// Opens a thread named on a note over that note.
    func openThread(_ slug: String) {
        dropClick()
        stack.open(.thread(slug), base: base)
    }

    /// Closes the page on top.
    func back() {
        dropClick()
        stack.back()
    }

    /// Opens what a link names over the page it was clicked on. While the note index is
    /// still being built the click waits for `resume`.
    func follow(_ target: String, in kb: KnowledgeBaseService) {
        dropClick()
        if target.trimmingCharacters(in: .whitespaces).hasPrefix("#") {
            openInObsidian(target)
            return
        }
        switch LabLinkRoute.route(target, state: kb.state, resolve: { kb.resolveWikilink($0) }) {
        case .wait:
            waiting = target
        case .page(let page):
            stack.open(page, base: base)
        case .missing where kb.index.existsInVault(target):
            // A vault file outside the notes, such as a day's action items.
            openInObsidian(target)
        case .missing:
            misses += 1
            let name = target.prefix { $0 != "#" && $0 != "|" }.trimmingCharacters(in: .whitespaces)
            missedClick = Missed(number: misses, name: LabThreadModel.noteName(name))
        }
    }

    /// The Lab's `kbWikilinkHandler`. A ticket id with no note behind it is left to open in
    /// Linear, as it does everywhere else; every other link is followed here.
    func handleWikilink(_ target: String, in kb: KnowledgeBaseService) -> Bool {
        if KBIndex.isTicketID(target), kb.resolveWikilink(target) == nil { return false }
        follow(target, in: kb)
        return true
    }

    /// The note index changed state: tries the waiting click again.
    func resume(in kb: KnowledgeBaseService) {
        if let waiting { follow(waiting, in: kb) }
    }

    /// The list was read again. When the chosen thread has left it, the pages open over it
    /// stay, with the findings page under them; with none open, the thread's own page says
    /// it is gone.
    func listChanged(from old: [String], to new: [String]) {
        guard let base, old.contains(base), !new.contains(base) else { return }
        waiting = nil
        if !stack.pages.isEmpty { self.base = nil }
    }

    /// The message for `click` has been up long enough.
    func clearMissed(_ click: Missed) {
        if missedClick == click { missedClick = nil }
    }

    private func dropClick() {
        waiting = nil
        if missedClick != nil { missedClick = nil }
    }
}
