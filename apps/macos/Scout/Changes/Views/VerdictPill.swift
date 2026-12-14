import SwiftUI

/// What a change's test has to say, when it has something to say. A change that is untested, still on trial,
/// or whose test showed no clear effect has no mark and gets no pill.
nonisolated enum VerdictMark: Equatable, Sendable, CaseIterable {
    case helped
    /// The test read it as making things worse, or the engine suspects it.
    case harmful
    /// A later change took it back.
    case undone

    var words: String {
        switch self {
        case .helped: return "Helped"
        case .harmful: return "Looks harmful"
        case .undone: return "Undone"
        }
    }

    var tone: DS.PillTone {
        switch self {
        case .helped: return .ok
        case .harmful: return .err
        case .undone: return .neutral
        }
    }

    /// Undone wins over harmful (there is nothing left to act on), harmful over helped.
    static func of(verdict: String?, suspect: Bool, undone: Bool) -> VerdictMark? {
        if undone || verdict == "rolled back" { return .undone }
        if suspect || verdict == "hurt" { return .harmful }
        if verdict == "helped" { return .helped }
        return nil
    }

    static func of(_ test: ChangeTest) -> VerdictMark? {
        of(verdict: test.verdict, suspect: test.suspect, undone: test.rolledBackBy != nil)
    }
}

/// A change's verdict as a pill: helped, looks harmful or undone. Draws nothing for any other change.
struct VerdictPill: View {
    let test: ChangeTest

    /// What a screen reader says for the pill; nil when there is none.
    static func spokenLabel(_ test: ChangeTest) -> String? {
        VerdictMark.of(test).map { "Verdict: \($0.words)" }
    }

    var body: some View {
        if let mark = VerdictMark.of(test) {
            DSPill(mark.words, tone: mark.tone)
                .accessibilityElement(children: .ignore)
                .accessibilityLabel("Verdict: \(mark.words)")
        }
    }
}
