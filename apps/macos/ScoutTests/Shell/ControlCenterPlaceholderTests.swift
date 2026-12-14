import Foundation
import Testing
@testable import Scout

/// Card C3: the Control Center shows real values or nothing, never a
/// hard-coded stand-in.
@Suite("Control Center placeholders")
struct ControlCenterPlaceholderTests {
    @Test("the Today column shows the vault's budget, or none")
    func budgetLine() {
        let reported = period(.reported, cost: 1.2)
        #expect(NowStripView.costLine(today: reported, dailyBudgetUSD: nil) == "cost $1.20")
        #expect(NowStripView.costLine(today: reported, dailyBudgetUSD: 0) == "cost $1.20")
        let line = NowStripView.costLine(today: reported, dailyBudgetUSD: 12.5)
        #expect(line.hasPrefix("cost $1.20 · budget "))
        #expect(line.contains("12.5"))
        #expect(line.hasSuffix("/day"))
        #expect(!line.contains("8.00"))
    }

    /// UI audit R1: the tile's cost is the usage summary's, so it agrees with the usage card
    /// and the status bar, and a cost no run measured is never a $0.
    @Test("the Today column's cost never shows an unmeasured $0")
    func costFromTheUsageSummary() {
        #expect(NowStripView.costLine(today: nil, dailyBudgetUSD: nil) == "cost —")
        #expect(NowStripView.costLine(today: period(.none, cost: 0), dailyBudgetUSD: nil) == "no cost yet")
        #expect(NowStripView.costLine(today: period(.unpriced, cost: 0), dailyBudgetUSD: nil) == "cost unknown")
        #expect(NowStripView.costLine(today: period(.partial, cost: 42.09), dailyBudgetUSD: nil) == "cost ≥$42.09")
        #expect(NowStripView.costLine(today: period(.priced, cost: 3.5), dailyBudgetUSD: nil) == "cost ≈$3.50")
        for kind in [UsageCostKind.reported, .priced, .partial, .unpriced] {
            let p = period(kind, cost: 7)
            #expect(NowStripView.costLine(today: p, dailyBudgetUSD: nil) == "cost \(UsageFormat.shortCost(p))")
        }
    }

    /// The tile's run count and its cost count the same day: the vault's, from the usage summary.
    @Test("the Today column counts the vault's day once the summary has loaded")
    func todayIsTheVaultsDay() {
        // The vault's day: 2026-11-17 in UTC+1 is 2026-11-16T23:00Z to 2026-11-17T23:00Z.
        let p = period(.reported, cost: 1)
        let iso = ISO8601DateFormatter()
        func run(_ at: String) -> Run {
            Run.make(type: .consolidation, startedAt: iso.date(from: at)!, endedAt: nil, status: .success)
        }
        let early = run("2026-11-16T23:30:00Z"), late = run("2026-11-17T23:30:00Z"), before = run("2026-11-16T22:30:00Z")
        let inTheVaultsDay = iso.date(from: "2026-11-17T20:00:00Z")!
        #expect(NowStripView.todayRuns([late, early, before], today: p, now: inTheVaultsDay).map(\.startedAt)
                == [early.startedAt])
        // Past the summary's day (its refresh after midnight failed): the host's day, never yesterday's count.
        var utcDay = Calendar(identifier: .gregorian); utcDay.timeZone = TimeZone(identifier: "UTC")!
        let nextDay = iso.date(from: "2026-11-18T00:30:00Z")!
        #expect(NowStripView.todayRuns([late, early, before], today: p, now: nextDay, calendar: utcDay).isEmpty)
        // Before the summary loads, the host's day: on a UTC host the 17th is a different window.
        var utc = Calendar(identifier: .gregorian); utc.timeZone = TimeZone(identifier: "UTC")!
        let noon = iso.date(from: "2026-11-17T12:00:00Z")!
        #expect(NowStripView.todayRuns([late, early, before], today: nil, now: noon, calendar: utc).map(\.startedAt)
                == [late.startedAt])
        #expect(p.contains(early.startedAt) == true && p.contains(late.startedAt) == false)
        #expect(p.ifCurrent(at: inTheVaultsDay) == p && p.ifCurrent(at: nextDay) == nil)
    }

    /// `todayRuns` works the day out once (`todayBounds`) and compares dates: the vault's day
    /// while it is current, the host's day otherwise, and the host's day for bounds that don't parse.
    @Test("today's bounds: the vault's day while current, else the host's")
    func todayBoundsPickTheRightDay() throws {
        let p = period(.reported, cost: 1)
        let iso = ISO8601DateFormatter()
        var utc = Calendar(identifier: .gregorian); utc.timeZone = TimeZone(identifier: "UTC")!
        let vaultDay = try #require(p.bounds)
        #expect(vaultDay == iso.date(from: "2026-11-16T23:00:00Z")!..<iso.date(from: "2026-11-17T23:00:00Z")!)

        let inTheVaultsDay = iso.date(from: "2026-11-17T20:00:00Z")!
        #expect(NowStripView.todayBounds(today: p, now: inTheVaultsDay, calendar: utc) == vaultDay)

        let hostDay = iso.date(from: "2026-11-18T00:00:00Z")!..<iso.date(from: "2026-11-19T00:00:00Z")!
        let nextDay = iso.date(from: "2026-11-18T00:30:00Z")!
        #expect(NowStripView.todayBounds(today: p, now: nextDay, calendar: utc) == hostDay)
        #expect(NowStripView.todayBounds(today: nil, now: nextDay, calendar: utc) == hostDay)

        let unparseable = UsagePeriod(start: "soon", end: "later", runs: 0, runsWithTokens: 0, sessions: 0,
                                      tokens: UsageTokens(input: 0, output: 0, cacheRead: 0, cacheCreation: 0),
                                      costUSD: 0, costKind: .none, pricedRuns: 0)
        #expect(unparseable.bounds == nil)
        #expect(NowStripView.todayBounds(today: unparseable, now: nextDay, calendar: utc) == hostDay)
    }

    private func period(_ kind: UsageCostKind, cost: Double) -> UsagePeriod {
        UsagePeriod(start: "2026-11-17T00:00:00+01:00", end: "2026-11-18T00:00:00+01:00", runs: 11, runsWithTokens: 11,
                    sessions: 11, tokens: UsageTokens(input: 1, output: 1, cacheRead: 0, cacheCreation: 0),
                    costUSD: cost, costKind: kind, pricedRuns: 7)
    }
}
