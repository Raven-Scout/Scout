import Foundation

/// Who a Health item is for: the five groups the page draws its cards in, worst first (spec
/// 2026-12-12 §4.1). The engine sets each item's group (`group` on a finding or a doctor item); an
/// engine before it sends none, and the app falls back to one small table of ids.
nonisolated enum HealthGroup: Int, CaseIterable, Sendable, Identifiable {
    /// Runs aren't happening or are failing, or a safety guarantee may have failed.
    case broken
    /// Something only the owner can decide, which won't clear by itself.
    case waiting
    /// Upkeep with a known fix. Today's runs are fine.
    case fix
    /// A safety check stopped something, and nothing got out.
    case guarded
    /// Clears by itself, or is a status line.
    case fyi

    var id: Int { rawValue }

    /// The engine's name for a group; nil for one this build doesn't know.
    init?(engine: String) {
        switch engine {
        case "broken": self = .broken
        case "waiting": self = .waiting
        case "fix": self = .fix
        case "guarded": self = .guarded
        case "fyi": self = .fyi
        default: return nil
        }
    }

    var title: String {
        switch self {
        case .broken: "Scout isn't working"
        case .waiting: "Waiting for you"
        case .fix: "Quick fixes"
        case .guarded: "Stopped by Scout's safety checks"
        case .fyi: "For your information"
        }
    }

    /// One line under a folded group's header saying what the group holds; nil for the open groups.
    var note: String? {
        switch self {
        case .broken, .waiting, .fix: nil
        case .guarded: "Scout stopped these. Nothing got out."
        case .fyi: "These clear by themselves, or are here so you know."
        }
    }

    /// Shown closed behind its count, and never counted in a headline.
    var isFolded: Bool { self == .guarded || self == .fyi }

    /// The fallback for an engine that sends no group, by the id before any ":". The rows are the
    /// app's old table (needs you → waiting, no action → fyi, upkeep → fix), except that an expired
    /// sign-in, which stops every run, is broken.
    static let table: [String: HealthGroup] = [
        "auth.expired": .broken,
        "engine.review_pending": .waiting,
        "engine.push_refused": .waiting,
        "runs.paused": .fyi,
        "runs.recurring": .fyi,
        "slot.fired_silent": .fyi,
        // The privacy check doing its job: it stopped something, and nothing was sent. (The engine
        // gives this warning no kind of its own; `HealthPlainWords.issueKind` names it.)
        "doctor.privacy-blocked": .guarded,
        // What the engine files as broken (doctor_items.py): an older engine that sends no group still
        // shows them as broken, never amber. Its errors are broken already (no row needed); a warning
        // or note needs its row. (`doctor.protection` itself also names the sandbox's fix-level
        // warnings and its status notes, so only the kind for protection that is off is broken.)
        "doctor.protection-off": .broken,
        "doctor.privacy-unchecked": .broken,
        "health.unavailable": .broken,
        "changes.unbrokered_attribution": .fix,
        "privacy.script-raw-kb-read": .fix,
        "privacy.script-raw-kb-read.internal": .fix,
        "doctor.kb-lint": .fix,
    ]

    /// An item's group. The engine's when it sent one (a group this build doesn't know waits for the
    /// owner: shown open, never folded away). Otherwise the table, by `kind`; anything broken until the
    /// owner acts is never folded, whatever the table says. Otherwise a red finding or an engine error
    /// is broken, a note is for information, and anything else waits for the owner.
    static func resolve(engine: String?, kind: String, severity: HealthSummary.Severity) -> HealthGroup {
        if let engine { return HealthGroup(engine: engine) ?? .waiting }
        if let row = table[HealthPlainWords.kind(kind)] {
            return severity == .problem && row.isFolded ? .broken : row
        }
        switch severity {
        case .problem: return .broken
        case .warning: return .waiting
        case .note: return .fyi
        }
    }

    /// A run-health finding's group. From an engine that sends none, failures that keep coming back
    /// are left alone only when the run history shows a Claude usage limit stopped every one of them
    /// (`runs`, the ledger rows): any other cause, or one that can't be told, is a quick fix.
    static func of(_ finding: RunHealth.Finding, runs: [RunLedgerEntry] = [], now: Date = Date()) -> HealthGroup {
        let severity = HealthSummary.Severity(engine: finding.severity)
        if finding.group == nil, severity != .problem, HealthPlainWords.kind(finding.id) == "runs.recurring",
           !HealthPlainWords.recurringIsUsageLimit(runs, now: now) {
            return .fix
        }
        return resolve(engine: finding.group, kind: finding.id, severity: severity)
    }
}
