import Foundation
import Testing
@testable import Scout

@Suite("SessionsFormat")
struct SessionsFormatTests {
    private let now = SessionsFixture.now

    @Test(arguments: [(40.0, "40s ago"), (720, "12m ago"), (7200, "2h ago"), (259_200, "3d ago"), (-5, "0s ago")])
    func agesUseTheEngineSpelling(secondsAgo: Double, expected: String) {
        #expect(SessionsFormat.ago(now.addingTimeInterval(-secondsAgo), now: now) == expected)
    }

    @Test func aMissingDateIsADash() {
        #expect(SessionsFormat.ago(nil, now: now) == "—")
    }

    /// A card says how long ago once: beside its state, unless its reason
    /// line already does.
    @Test func aCardShowsItsAgeOnlyWhenItsReasonDoesNot() throws {
        let index = try SessionsFixture.index()
        func age(_ id: String) throws -> String? {
            SessionsFormat.cardAge(try #require(SessionsFixture.session(id, in: index)), now: now)
        }
        #expect(try age("local_A") == "1h ago")     // "changes requested on PR #98"
        #expect(try age("local_W") == "1d ago")     // "PR #77 awaiting review 5d": the review's wait, not the age
        #expect(try age("local_D") == "2h ago")     // "archived"
        #expect(try age("local_R") == nil)          // "active 40s ago"
        #expect(try age("local_C") == nil)          // "open, idle 12m ago"
        #expect(try age("local_U") == nil)          // "last active 30m ago"
        #expect(try age("local_S") == nil)          // "dirty worktree, idle 6d"
    }

    @Test(arguments: [
        ("active 40s ago", true), ("open, idle 12m ago", true), ("last active 3h ago", true),
        ("idle 6d", true), ("dirty worktree, idle 6d", true),
        ("PR #77 awaiting review 5d", false), ("ended on a question", false),
        ("checks pending", false), ("archived", false), ("", false),
    ])
    func reasonsThatAlreadyGiveAnAge(reason: String, expected: Bool) {
        #expect(SessionsFormat.reasonGivesAge(reason) == expected)
    }

    @Test func prChipsCarryReviewAndChecks() throws {
        let index = try SessionsFixture.index()
        func chip(_ id: String) -> String? { SessionsFixture.session(id, in: index)?.pr.map(SessionsFormat.prChip) }
        #expect(chip("local_A") == "#98 · changes requested · ✗")
        #expect(chip("local_R") == "#102 · review required · ✓")
        #expect(chip("local_Q") == "#81 · draft · …")
        #expect(chip("local_U") == "#110")
        #expect(chip("local_M") == "#60 · merged · ✓")
    }

    @Test func freshnessNamesALonePRProblemAndCountsSeveral() {
        let refreshed = now.addingTimeInterval(-10)
        let checked = now.addingTimeInterval(-120)
        #expect(SessionsFormat.freshness(lastRefreshAt: refreshed, prFinishedAt: checked, prErrors: [], now: now)
                == "updated 10s ago · PRs checked 2m ago")
        #expect(SessionsFormat.freshness(lastRefreshAt: refreshed, prFinishedAt: checked,
                                         prErrors: ["gh not found on PATH — PR states unknown"], now: now)
                == "updated 10s ago · PR check failed: gh not found on PATH — PR states unknown")
        #expect(SessionsFormat.freshness(lastRefreshAt: nil, prFinishedAt: checked,
                                         prErrors: ["pr view failed: example-org/example-repo#98", "pr view failed: example-org/example-repo#102"],
                                         now: now)
                == "PR check: 2 problems")
        #expect(SessionsFormat.freshness(lastRefreshAt: nil, prFinishedAt: nil, prErrors: [], now: now)
                == "Reading your Claude Code sessions…")
    }

    @Test func modelsLoseTheirClaudePrefix() {
        #expect(SessionsFormat.shortModel("claude-opus-5") == "opus-5")
        #expect(SessionsFormat.shortModel("gpt-x") == "gpt-x")
    }

    @Test func theFreshnessLineSplitsIntoItsUpdatedAndPRHalves() {
        let refreshed = now.addingTimeInterval(-10)
        let checked = now.addingTimeInterval(-120)
        #expect(SessionsFormat.updatedPart(lastRefreshAt: refreshed, now: now) == "updated 10s ago")
        #expect(SessionsFormat.updatedPart(lastRefreshAt: nil, now: now) == nil)
        #expect(SessionsFormat.prCheckPart(prFinishedAt: checked, prErrors: ["a", "b"], now: now) == "PR check: 2 problems")
        #expect(SessionsFormat.prCheckPart(prFinishedAt: nil, prErrors: ["a"], now: now) == nil)
        #expect(SessionsFormat.prProblemsSummary(count: 1).contains("a pull request"))
        #expect(SessionsFormat.prProblemsSummary(count: 2).contains("2 pull requests"))
    }

    @Test func prProblemDetailsAreOneLinePerProblem() {
        let errors = [SessionSourceError(source: "gh", message: "pr view failed: example-org/example-repo#98"),
                      SessionSourceError(source: "gh", message: "pr view failed: example-org/example-repo#102")]
        #expect(PRCheckProblemsView.details(errors)
                == "gh: pr view failed: example-org/example-repo#98\ngh: pr view failed: example-org/example-repo#102")
    }
}
