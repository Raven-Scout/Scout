import SwiftUI

/// What the Daily Briefing knows about its rows beyond the parse, read off the main actor.
nonisolated struct BriefingRowFacts: Equatable, Sendable {
    var changes: [String: DayChange] = [:]
    var day: Date? = nil
    var spaces: [String: String] = [:]
    var spaceOptions: [String] = []
    static let none = BriefingRowFacts()

    /// Reuse the last known spaces and badges while a new parse of this day is being enriched.
    mutating func beginLoading(for displayedDay: Date) {
        if day != displayedDay { self = .none }
    }
}

extension EnvironmentValues {
    @Entry var briefingRowFacts: BriefingRowFacts = .none
}
