import SwiftUI

// In-app targets for a task's `- Refs:` chips (Raven-Scout/Scout#295): an
// entity chip opens its note (in the Knowledge Base tab, or on the Daily
// Briefing's page stack from a page), a cross-ref chip opens the tagged
// action item's page.

/// A closure in the environment that compares by its owner, never by the closure.
/// The views reading these handlers are the Action Items cards (#83/#88 hot
/// path); a bare closure is a new value on every parent body run, which
/// would invalidate every card each time `AppState` publishes anything.
/// Each handler routes to a stable owner, so one owner's actions compare
/// equal across renders and skipping the update is safe.
///
/// A view that overrides an action an ancestor set (a Daily Briefing page
/// opening notes on its stack instead of the window's Knowledge Base) names
/// itself as `owner`: a different owner is a different value, so SwiftUI
/// hands the override down instead of keeping the ancestor's as unchanged.
struct StableAction<Input>: Equatable {
    /// Every action made without an owner shares this one.
    static var sharedOwner: String { "" }

    let owner: String
    let run: (Input) -> Void

    init(owner: String = sharedOwner, _ run: @escaping (Input) -> Void) {
        self.owner = owner
        self.run = run
    }

    func callAsFunction(_ input: Input) { run(input) }

    static func == (lhs: Self, rhs: Self) -> Bool { lhs.owner == rhs.owner }
}

/// Opens a KB note by wikilink target (e.g. `people/alex`) in the Knowledge
/// Base tab. Set on the Action Items tab; nil elsewhere, where entity links
/// keep opening `obsidian://`.
private struct OpenKBNoteKey: EnvironmentKey {
    static let defaultValue: StableAction<String>? = nil
}

/// Opens the page of the action item tagged `[#TAG]` (tag without `#`). Set by
/// the Daily Briefing; nil elsewhere, where cross-ref chips stay inert.
private struct RevealTaggedTaskKey: EnvironmentKey {
    static let defaultValue: StableAction<String>? = nil
}

/// Called when a task row appears, so Back from a page can scroll to a row it
/// just paged in once that row exists.
private struct TaskRowAppearedKey: EnvironmentKey {
    static let defaultValue: StableAction<UUID>? = nil
}

extension EnvironmentValues {
    var openKBNote: StableAction<String>? {
        get { self[OpenKBNoteKey.self] }
        set { self[OpenKBNoteKey.self] = newValue }
    }

    var revealTaggedTask: StableAction<String>? {
        get { self[RevealTaggedTaskKey.self] }
        set { self[RevealTaggedTaskKey.self] = newValue }
    }

    var taskRowAppeared: StableAction<UUID>? {
        get { self[TaskRowAppearedKey.self] }
        set { self[TaskRowAppearedKey.self] = newValue }
    }
}

/// What the Knowledge Base tab does with a note another tab asked it to open.
enum KBNoteRequest {
    enum Outcome: Equatable {
        /// The index isn't built yet; try again when the service has loaded.
        case wait
        /// Select this repo-relative path.
        case open(String)
        /// No such note, or no KB: open it in Obsidian instead.
        case fallback
    }

    static func outcome(target: String, state: KnowledgeBaseService.State,
                        resolve: (String) -> String?) -> Outcome {
        switch state {
        case .idle, .loading: return .wait
        case .loaded:         return resolve(target).map(Outcome.open) ?? .fallback
        case .missing, .failed: return .fallback
        }
    }

    /// The `obsidian://` URL entity chips opened before Raven-Scout/Scout#295.
    static func fallbackURL(for target: String) -> URL? {
        TaskDeepLink.entity(path: target, label: nil).openURL(linearWorkspace: "")
    }
}
