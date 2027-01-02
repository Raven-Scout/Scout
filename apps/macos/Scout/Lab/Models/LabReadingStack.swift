import Foundation

/// A page opened from a link inside the Lab.
nonisolated enum LabReadingPage: Hashable, Sendable {
    case thread(String)   // slug
    case note(String)     // vault-relative path
}

/// The pages opened inside the Lab, so Back works. They sit above the base: the list's thread,
/// or the findings page.
nonisolated struct LabReadingStack: Equatable, Sendable {
    private(set) var pages: [LabReadingPage] = []

    var top: LabReadingPage? { pages.last }

    /// Opening the base thread empties the stack; opening a page already in it returns there.
    /// `base` is the slug of the thread the list shows, nil over the findings page.
    mutating func open(_ page: LabReadingPage, base: String?) {
        if let base, page == .thread(base) {
            clear()
        } else if let index = pages.firstIndex(of: page) {
            pages.removeSubrange((index + 1)...)
        } else {
            pages.append(page)
        }
    }

    mutating func back() {
        _ = pages.popLast()
    }

    mutating func clear() {
        pages = []
    }
}

/// Where a link clicked in the Lab leads.
nonisolated enum LabLinkRoute: Equatable, Sendable {
    /// The index isn't built yet; try again when the service has loaded.
    case wait
    case page(LabReadingPage)
    /// No such note, or no KB. Holds the target as it was asked for.
    case missing(String)

    static func route(_ target: String, state: KnowledgeBaseService.State,
                      resolve: (String) -> String?) -> LabLinkRoute {
        switch KBNoteRequest.outcome(target: target, state: state, resolve: resolve) {
        case .wait:
            return .wait
        case .open(let path):
            return .page(threadSlug(ofPath: path).map(LabReadingPage.thread) ?? .note(path))
        case .fallback:
            return .missing(target)
        }
    }

    /// The slug when `path` is a thread's front page (`knowledge-base/lab/<slug>/<slug>.md`), else nil.
    static func threadSlug(ofPath path: String) -> String? {
        let parts = path.split(separator: "/", omittingEmptySubsequences: false)
        guard parts.count == 4, parts[0] == "knowledge-base", parts[1] == "lab",
              parts[3] == "\(parts[2]).md" else { return nil }
        return String(parts[2])
    }
}
