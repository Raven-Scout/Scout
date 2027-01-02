import Foundation
import Testing
@testable import Scout

/// What the Today page says about the daily budget (#291): today's spend against it, and the
/// offer to raise it for a run that was skipped over it. Names, dates and figures are invented.
@MainActor
@Suite("Today — daily budget")
struct TodayBudgetTests {
    private static let now = try! Date("2026-03-10T15:30:00Z", strategy: .iso8601)

    private static func today(_ kind: UsageCostKind, cost: Double) -> UsagePeriod {
        UsagePeriod(start: "2026-03-10T00:00:00Z", end: "2026-03-11T00:00:00Z", runs: 4, runsWithTokens: 4, sessions: 4,
                    tokens: UsageTokens(input: 1, output: 1, cacheRead: 0, cacheCreation: 0),
                    costUSD: cost, costKind: kind, pricedRuns: 3)
    }

    private static func gate(spent: Double, over: Bool, raiseTo: Double?, daily: Double = 50, hours: Int = 5) -> UsageGate {
        UsageGate(dailyUSD: daily, windowHours: hours, spentUSD: spent, skipAtUSD: 8.34, over: over, raiseToUSD: raiseTo)
    }

    private static func run(_ outcome: String, hoursAgo: Double, reason: String? = nil,
                            slot: String = "evening-consolidation") -> RunLedgerEntry {
        let end = now.addingTimeInterval(-hoursAgo * 3600)
        return RunLedgerEntry(slot: slot, startedAt: end, finishedAt: end, outcome: outcome, skipReason: reason)
    }

    // MARK: Today's spend

    @Test("today's spend is shown against the daily budget")
    func spend() {
        #expect(TodayBudget.spendLine(today: Self.today(.reported, cost: 12.4), dailyUSD: 50)
                == "Spent today: $12.40 of your $50 daily budget")
        #expect(TodayBudget.spendLine(today: Self.today(.reported, cost: 1), dailyUSD: 12.5)
                == "Spent today: $1.00 of your $12.50 daily budget")
        // The budget hasn't been read: the spend alone, never a made-up budget (card C3).
        #expect(TodayBudget.spendLine(today: Self.today(.reported, cost: 1), dailyUSD: nil) == "Spent today: $1.00")
    }

    @Test("a cost that wasn't measured is never shown as one")
    func unmeasured() {
        #expect(TodayBudget.spendLine(today: Self.today(.priced, cost: 3.35), dailyUSD: 50)
                == "Spent today: about $3.35 of your $50 daily budget")
        #expect(TodayBudget.spendLine(today: Self.today(.partial, cost: 42.09), dailyUSD: 50)
                == "Spent today: at least $42.09 of your $50 daily budget")
        #expect(TodayBudget.spendLine(today: Self.today(.unpriced, cost: 0), dailyUSD: 50)
                == "Spent today: unknown · daily budget $50")
        #expect(TodayBudget.spendLine(today: Self.today(.none, cost: 0), dailyUSD: 50)
                == "No spend yet today · daily budget $50")
        #expect(TodayBudget.spendLine(today: nil, dailyUSD: 50) == nil, "nothing is claimed before the usage is read")
    }

    // MARK: Which run

    @Test("the offer is for the newest run, skipped over the owner's own budget")
    func newestSkip() {
        let skip = Self.run("skipped_budget", hoursAgo: 2, reason: "cost_cap")
        let runs = [Self.run("ok", hoursAgo: 6), skip, Self.run("ok", hoursAgo: 4)]
        #expect(TodayBudget.latestOverBudgetSkip(runs, now: Self.now) == skip)
        // Another run was going: that says nothing about the budget.
        #expect(TodayBudget.latestOverBudgetSkip(runs + [Self.run("skipped_lock", hoursAgo: 1)], now: Self.now) == skip)
        #expect(TodayBudget.latestOverBudgetSkip([], now: Self.now) == nil)
    }

    @Test("no offer once a run has started since, or after a day")
    func offerEnds() {
        let skip = Self.run("skipped_budget", hoursAgo: 2, reason: "cost_cap")
        #expect(TodayBudget.latestOverBudgetSkip([skip, Self.run("ok", hoursAgo: 1)], now: Self.now) == nil)
        #expect(TodayBudget.latestOverBudgetSkip([skip, Self.run("failed", hoursAgo: 1)], now: Self.now) == nil)
        // The check looks at the budget first, so a skip for a usage limit means there was room.
        let limit = Self.run("skipped_budget", hoursAgo: 1, reason: "usage_limit")
        #expect(TodayBudget.latestOverBudgetSkip([skip, limit], now: Self.now) == nil)
        #expect(TodayBudget.latestOverBudgetSkip([Self.run("skipped_budget", hoursAgo: 25, reason: "cost_cap")],
                                                 now: Self.now) == nil)
    }

    @Test("raising the budget is offered only for a skip that raising it answers",
          arguments: ["usage_limit", "rate_limit", "recent_failure", "token_cap", nil] as [String?])
    func otherBudgetSkips(_ reason: String?) {
        let skip = Self.run("skipped_budget", hoursAgo: 1, reason: reason)
        #expect(!skip.isOverBudgetSkip)
        #expect(TodayBudget.latestOverBudgetSkip([skip], now: Self.now) == nil)
    }

    // MARK: The offer

    private static let skipped = run("skipped_budget", hoursAgo: 1, reason: "cost_cap")

    @Test("while the next run would be skipped too, the offer says why and to what")
    func stillOver() {
        let offer = TodayBudget.offer(for: Self.skipped, gate: Self.gate(spent: 9.1, over: true, raiseTo: 60), dailyUSD: nil)
        #expect(offer.title == "Scout skipped \(HealthPanelModel.line(Self.skipped).title): over budget")
        #expect(offer.message == "With your $50 daily budget, a run is skipped once the runs of the last 5 hours cost $8.34. "
                + "They have cost $9.10, so the next run would be skipped too.")
        #expect(offer.dailyUSD == 50)
        #expect(offer.raiseToUSD == 60)
        #expect(!offer.title.contains("_") && !offer.title.contains("-"))
    }

    @Test("once the spend has moved out of the window there is nothing to raise")
    func roomAgain() {
        let offer = TodayBudget.offer(for: Self.skipped, gate: Self.gate(spent: 2, over: false, raiseTo: nil, hours: 1),
                                      dailyUSD: nil)
        #expect(offer.raiseToUSD == nil)
        #expect(offer.message.contains("the last hour cost $8.34"))
        #expect(offer.message.hasSuffix("They have cost $2.00 now, so the next run can start."))
    }

    @Test("a budget of 0 gets no amount, and an engine without the figures gets no figures")
    func noAmount() {
        let zero = TodayBudget.offer(for: Self.skipped, gate: Self.gate(spent: 0, over: true, raiseTo: nil, daily: 0),
                                     dailyUSD: nil)
        #expect(zero.raiseToUSD == nil)
        let older = TodayBudget.offer(for: Self.skipped, gate: nil, dailyUSD: 50)
        #expect(older.dailyUSD == 50)
        #expect(older.raiseToUSD == nil)
        #expect(!older.message.contains("$"))
    }

    @Test("the confirmation names both budgets")
    func confirmation() {
        #expect(TodayBudget.raiseTitle(60) == "Raise to $60 a day…")
        #expect(TodayBudget.confirmTitle(from: 50, to: 60) == "Raise the daily budget from $50 to $60?")
        #expect(TodayBudget.confirmTitle(from: nil, to: 60) == "Raise the daily budget to $60?")
        #expect(TodayBudget.confirmButton(60) == "Raise to $60")
    }

    @Test("the window's spend is read again for another skip and every 15 minutes")
    func readKey() {
        let key = BudgetSkipOffer.readKey(Self.skipped, now: Self.now)
        #expect(key == BudgetSkipOffer.readKey(Self.skipped, now: Self.now.addingTimeInterval(60)))
        #expect(key != BudgetSkipOffer.readKey(Self.skipped, now: Self.now.addingTimeInterval(900)))
        #expect(key != BudgetSkipOffer.readKey(Self.run("skipped_budget", hoursAgo: 3, reason: "cost_cap"), now: Self.now))
    }
}
