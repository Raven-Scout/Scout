import Foundation

/// Who a Health card is for: the three groups the page draws its cards in. The engine's findings carry
/// a severity, not whether the owner has to act, so the app keeps one small table of finding ids.
nonisolated enum HealthGroup: Int, CaseIterable, Sendable, Identifiable {
    /// The owner decides something or takes a step nobody else can.
    case needsYou
    /// It clears by itself.
    case noAction
    /// Clean-up that never affects today's runs.
    case upkeep

    var id: Int { rawValue }

    var title: String {
        switch self {
        case .needsYou: "Needs you"
        case .noAction: "No action needed"
        case .upkeep: "Upkeep"
        }
    }

    /// One line under an opened group's header saying what the group holds; nil for "Needs you".
    var note: String? {
        switch self {
        case .needsYou: nil
        case .noAction: "These clear by themselves. They are listed so you know they happened."
        case .upkeep: "Clean-up that doesn't affect today's runs."
        }
    }

    /// The table. A finding about one schedule or one file (`slot.fired_silent:<key>`,
    /// `privacy.script-raw-kb-read:<path>`) is listed by the part before the colon.
    static let table: [String: HealthGroup] = [
        // A sign-in only the owner can do; a change to Scout's own code waiting for an OK, and
        // attempts to send one that were stopped.
        "auth.expired": .needsYou,
        "engine.review_pending": .needsYou,
        "engine.push_refused": .needsYou,
        // A usage limit that lifts by itself, the failures it caused, and a run that ended without
        // saying how: the next run of that schedule covers it.
        "runs.paused": .noAction,
        "runs.recurring": .noAction,
        "slot.fired_silent": .noAction,
        // The privacy check doing its job: it stopped something, and nothing was sent. (The engine
        // gives this warning no kind of its own; `HealthPlainWords.issueKind` names it.)
        "doctor.privacy-blocked": .noAction,
        // An out-of-date script, scripts in the Scout folder that read notes without privacy labels,
        // and a size setting to adjust.
        "changes.unbrokered_attribution": .upkeep,
        "privacy.script-raw-kb-read": .upkeep,
        "privacy.script-raw-kb-read.internal": .upkeep,
        "doctor.kb-lint": .upkeep,
    ]

    /// The group for an engine finding id. An id the table doesn't know needs the owner: an unknown
    /// kind is shown open, never folded away.
    static func group(forFindingID id: String) -> HealthGroup {
        let kind = id.split(separator: ":", maxSplits: 1, omittingEmptySubsequences: false).first.map(String.init) ?? id
        return table[kind] ?? .needsYou
    }
}
