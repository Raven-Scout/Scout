import SwiftUI

/// What the Today page says about the daily budget (#291): today's spend against it, and, for a
/// run skipped because the budget was spent, why and what raising it would take. Pure: the usage
/// summary, the budget settings, the run history and the clock are arguments.
///
/// Today's spend and a skip count different things, so the words keep them apart: the spend is
/// the day's, while the engine's budget check sums a rolling window (`UsageGate`).
enum TodayBudget {
    /// What to say, and offer, for one run skipped for being over budget.
    struct Offer: Equatable {
        /// "Scout skipped Evening consolidation: over budget".
        let title: String
        /// Why, in the budget check's own figures, and whether the next run can start.
        let message: String
        /// The daily budget now; nil until it has been read.
        let dailyUSD: Double?
        /// The daily budget to offer; nil when a run can start already, or raising it isn't the answer.
        let raiseToUSD: Double?
    }

    /// An over-budget skip is said on the Today page for this long at most.
    static let skipShownFor: TimeInterval = 24 * 3600

    // MARK: Today's spend

    /// "Spent today: $3.35 of your $50 daily budget". A cost no run measured reads "unknown" or
    /// "at least", never $0 (UI audit R1). nil until today's usage has been read, and the budget is
    /// left off until it has.
    static func spendLine(today: UsagePeriod?, dailyUSD: Double?) -> String? {
        guard let today else { return nil }
        let budget = dailyUSD.map(UsageFormat.budget)
        let spent: String
        switch today.costKind {
        case .none:     return budget.map { "No spend yet today · daily budget \($0)" } ?? "No spend yet today"
        case .unpriced: return "Spent today: unknown" + (budget.map { " · daily budget \($0)" } ?? "")
        case .reported: spent = UsageFormat.dollars(today.costUSD)
        case .priced:   spent = "about \(UsageFormat.dollars(today.costUSD))"
        case .partial:  spent = "at least \(UsageFormat.dollars(today.costUSD))"
        }
        return "Spent today: \(spent)" + (budget.map { " of your \($0) daily budget" } ?? "")
    }

    static func spendLine(_ state: AppState, now: Date = Date()) -> String? {
        let summary = state.scoutUsageService.summary
        return spendLine(today: summary?.today.ifCurrent(at: now), dailyUSD: dailyUSD(state))
    }

    /// The daily budget, from the usage summary (read after every run, so an edit by hand shows),
    /// else from the budget settings (an engine whose summary doesn't carry it).
    static func dailyUSD(_ state: AppState) -> Double? {
        state.scoutUsageService.summary?.gate?.dailyUSD ?? state.budgetSettingsService.settings?.dailyUSD
    }

    // MARK: The skipped run

    /// The run to make the offer for: the newest one, when it was skipped over the owner's budget in
    /// the last day. A run that has started since, or was held back only for a usage limit (the check looks
    /// at the owner's budget first), found room, so there is nothing left to offer. Any other skip (another
    /// run was going) says nothing about the budget.
    static func latestOverBudgetSkip(_ runs: [RunLedgerEntry], now: Date = Date()) -> RunLedgerEntry? {
        let newest = runs.filter { !$0.isSkip || $0.outcome == "skipped_budget" }.max { $0.finishedAt < $1.finishedAt }
        guard let newest, newest.isOverBudgetSkip,
              now.timeIntervalSince(newest.finishedAt) < skipShownFor else { return nil }
        return newest
    }

    static func offer(for entry: RunLedgerEntry, gate: UsageGate?, dailyUSD: Double?) -> Offer {
        let title = "Scout skipped \(HealthPanelModel.line(entry).title): over budget"
        guard let gate else {
            return Offer(title: title, message: "Scout's runs had used the share of the daily budget they may spend at once.",
                         dailyUSD: dailyUSD, raiseToUSD: nil)
        }
        let hours = gate.windowHours == 1 ? "hour" : "\(gate.windowHours) hours"
        let limit = "With your \(UsageFormat.budget(gate.dailyUSD)) daily budget, a run is skipped once the runs of "
            + "the last \(hours) cost \(UsageFormat.dollars(gate.skipAtUSD))."
        let now = gate.over
            ? "They have cost \(UsageFormat.dollars(gate.spentUSD)), so the next run would be skipped too."
            : "They have cost \(UsageFormat.dollars(gate.spentUSD)) now, so the next run can start."
        return Offer(title: title, message: "\(limit) \(now)", dailyUSD: gate.dailyUSD,
                     raiseToUSD: gate.over ? gate.raiseToUSD : nil)
    }

    // MARK: Words

    static let settingsTitle = "Budget settings"
    static func raiseTitle(_ amount: Double) -> String { "Raise to \(UsageFormat.budget(amount)) a day…" }
    static func confirmTitle(from now: Double?, to amount: Double) -> String {
        let from = now.map { "from \(UsageFormat.budget($0)) " } ?? ""
        return "Raise the daily budget \(from)to \(UsageFormat.budget(amount))?"
    }
    static func confirmButton(_ amount: Double) -> String { "Raise to \(UsageFormat.budget(amount))" }
    static let confirmMessage = "Every scheduled run follows the new budget until you change it. "
        + "The skipped run doesn't start by itself: use Run now for that."
}

/// A run skipped for being over budget: why, and one press (then a confirmation) to raise the daily
/// budget. On the Today page's Runs card, and on the run's own page in Health.
struct BudgetSkipOffer: View {
    let entry: RunLedgerEntry
    /// The run's log and exit code, behind "Details".
    var details: String? = nil

    @EnvironmentObject var state: AppState
    @Environment(\.openSettings) private var openSettings
    /// The amount being confirmed: the one the button showed, whatever is read meanwhile.
    @State private var confirming: Double?
    @State private var isRaising = false
    @State private var raiseError: String?

    var body: some View {
        // `MinuteTick`: the window moves on, so what it holds is read again (`readKey`).
        Observing(state.scoutUsageService, state.budgetSettingsService, MinuteTick.shared) { content }
    }

    @ViewBuilder private var content: some View {
        let offer = TodayBudget.offer(for: entry, gate: state.scoutUsageService.summary?.gate,
                                      dailyUSD: TodayBudget.dailyUSD(state))
        VStack(alignment: .leading, spacing: 6) {
            ProblemView(problem: Problem(severity: offer.raiseToUSD == nil ? .info : .warning, title: offer.title,
                                         impact: offer.message, details: details),
                        actions: actions(offer))
            if let raiseError {
                Text("Couldn't raise the budget: \(raiseError)")
                    .font(DS.font(.caption))
                    .foregroundStyle(DS.Status.warn)
                    .fixedSize(horizontal: false, vertical: true)
                    .textSelection(.enabled)
            }
        }
        .task(id: Self.readKey(entry)) {
            await state.scoutUsageService.refresh()
        }
        .confirmationDialog(
            TodayBudget.confirmTitle(from: offer.dailyUSD, to: confirming ?? offer.raiseToUSD ?? 0),
            isPresented: Binding(get: { confirming != nil }, set: { if !$0 { confirming = nil } }),
            titleVisibility: .visible,
            presenting: confirming
        ) { amount in
            Button(TodayBudget.confirmButton(amount)) { raise(to: amount) }
            Button("Cancel", role: .cancel) { }
        } message: { _ in
            Text(TodayBudget.confirmMessage)
        }
    }

    private func actions(_ offer: TodayBudget.Offer) -> [ProblemAction] {
        var out: [ProblemAction] = []
        if let amount = offer.raiseToUSD {
            out.append(ProblemAction(isRaising ? "Raising…" : TodayBudget.raiseTitle(amount)) {
                if !isRaising { confirming = amount }
            })
        }
        out.append(ProblemAction(TodayBudget.settingsTitle) {
            HelpActions.showSettings(openSettings, at: SettingsAnchor.budget)
        })
        return out
    }

    private func raise(to amount: Double) {
        isRaising = true
        raiseError = nil
        Task {
            do {
                try await state.budgetSettingsService.raiseDaily(to: amount)
            } catch {
                raiseError = error.localizedDescription
            }
            // The new limit, and whether the next run can start now.
            await state.scoutUsageService.refresh()
            isRaising = false
        }
    }

    /// Changes when the window's spend needs reading again: another skip, or every 15 minutes, since
    /// runs leave the window without anything being written. (`AppState` reads it again for a new budget.)
    static func readKey(_ entry: RunLedgerEntry, now: Date = Date()) -> String {
        "\(entry.id)|\(Int(now.timeIntervalSince1970 / 900))"
    }
}
