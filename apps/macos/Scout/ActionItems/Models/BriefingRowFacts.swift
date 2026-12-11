import SwiftUI

/// What the Daily Briefing knows about its rows beyond the parse, read off the main actor.
nonisolated struct BriefingRowFacts: Equatable, Sendable {
    var changes: [String: DayChange] = [:]
    var day: Date? = nil
    static let none = BriefingRowFacts()
}

extension EnvironmentValues {
    @Entry var briefingRowFacts: BriefingRowFacts = .none
}
