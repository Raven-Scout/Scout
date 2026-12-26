import Combine
import Foundation

/// The owner's two answers to a proposal, given on its card in the list.
nonisolated enum LabProposalAnswer: Equatable, Sendable {
    case approve, decline

    /// The button: the same verb the thread page's header runs.
    var verb: LabVerb { self == .approve ? .approve : .reject }

    /// What the engine runs: `lab approve` or `lab reject`.
    func op(_ slug: String) -> LabOp {
        self == .approve ? .approve(slug: slug) : .reject(slug: slug, reason: nil)
    }
}

/// Where one proposal card's answer stands. No entry means the card is waiting for one.
nonisolated enum LabAnswerState: Equatable, Sendable {
    /// Sent; the engine hasn't answered. The card stays, its buttons wait.
    case sending(LabProposalAnswer)
    /// The engine refused it. The card stays and can be answered again; `details` holds what
    /// the engine said, for "Technical details".
    case refused(LabProposalAnswer, details: [String])
}

/// The proposal cards' answers. A card is drawn for every thread the list says is proposed, so
/// it leaves only when the engine has taken the answer and the list has been re-read
/// (`LabActions.attempt` re-reads it either way). Nothing is removed on the click itself.
@MainActor
final class LabProposalAnswers: ObservableObject {
    @Published private(set) var states: [String: LabAnswerState] = [:]

    func state(_ slug: String) -> LabAnswerState? { states[slug] }

    /// Sends `answer` for `slug` through `perform`, once: a card already waiting for the
    /// engine ignores a second click.
    func answer(_ slug: String, _ answer: LabProposalAnswer,
                perform: (LabOp) async -> LabWriteOutcome) async {
        if case .sending = states[slug] { return }
        states[slug] = .sending(answer)
        switch await perform(answer.op(slug)) {
        case .done:
            states[slug] = nil
        case .refused(let problem):
            states[slug] = .refused(answer, details: Self.details(problem))
        }
    }

    /// Clears a refusal's message (the owner dismissed it).
    func dismiss(_ slug: String) {
        if case .refused = states[slug] { states[slug] = nil }
    }

    // MARK: - Pure rules

    /// The proposals drawn as cards, in the list's order: every thread still proposed.
    nonisolated static func cardSlugs(_ list: LabListDocument?) -> [String] {
        list.map(LabListModel.proposalSlugs) ?? []
    }

    /// The card's line for `state`, in plain words; nil while it waits for an answer.
    nonisolated static func message(_ state: LabAnswerState?) -> String? {
        switch state {
        case .none:
            return nil
        case .sending(.approve):
            return "Approving…"
        case .sending(.decline):
            return "Declining…"
        case .refused(let answer, _):
            let verb = answer == .approve ? "approve" : "decline"
            return "That didn't go through: Scout couldn't \(verb) this proposal, so nothing changed. You can try again."
        }
    }

    /// Whether the card's buttons take a click.
    nonisolated static func canAnswer(_ state: LabAnswerState?) -> Bool {
        if case .sending = state { return false }
        return true
    }

    /// What the engine said, for "Technical details": the problem's message, then its details,
    /// each line once.
    static func details(_ problem: WriteProblem) -> [String] {
        let lines = ([problem.message] + (problem.details.map { [$0] } ?? []))
            .flatMap { $0.components(separatedBy: .newlines) }
            .map { $0.trimmingCharacters(in: .whitespaces) }
            .filter { !$0.isEmpty }
        var once: [String] = []
        for line in lines where !once.contains(line) { once.append(line) }
        return once
    }
}
