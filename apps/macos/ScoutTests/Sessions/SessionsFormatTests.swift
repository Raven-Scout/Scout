import Foundation
import Testing
@testable import Scout

@Suite("SessionsFormat")
struct SessionsFormatTests {
    private let now = SessionsFixture.now

    @Test(arguments: [
        (40.0, "just now"), (720, "12 min ago"), (7200, "2 h ago"), (86_400, "1 day ago"),
        (259_200, "3 days ago"), (-5, "just now"),
    ])
    func agesReadInWords(secondsAgo: Double, expected: String) {
        #expect(SessionsFormat.age(now.addingTimeInterval(-secondsAgo), now: now) == expected)
    }

    @Test func aMissingDateHasNoAge() {
        #expect(SessionsFormat.age(nil, now: now) == nil)
    }

    /// The page says nothing about its own upkeep while the list is fresh.
    @Test func theListsAgeIsOnlySaidOnceItIsOld() {
        #expect(SessionsFormat.staleNote(lastReadAt: nil, now: now) == nil)
        #expect(SessionsFormat.staleNote(lastReadAt: now.addingTimeInterval(-10), now: now) == nil)
        #expect(SessionsFormat.staleNote(lastReadAt: now.addingTimeInterval(-300), now: now) == nil)
        #expect(SessionsFormat.staleNote(lastReadAt: now.addingTimeInterval(-600), now: now) == nil)
        #expect(SessionsFormat.staleNote(lastReadAt: now.addingTimeInterval(-720), now: now) == "Last read 12 min ago")
        #expect(SessionsFormat.staleNote(lastReadAt: now.addingTimeInterval(-7200), now: now) == "Last read 2 h ago")
    }

    @Test func modelsLoseTheirClaudePrefix() {
        #expect(SessionsFormat.shortModel("claude-opus-5") == "opus-5")
        #expect(SessionsFormat.shortModel("gpt-x") == "gpt-x")
    }

    @Test func uncheckedPullRequestsAreCountedInASentence() {
        #expect(SessionsFormat.prProblemsSummary(count: 1).contains("a pull request"))
        #expect(SessionsFormat.prProblemsSummary(count: 2).contains("2 pull requests"))
        #expect(SessionsFormat.prProblemsSummary(count: 2).contains("may be out of date"))
    }

    @Test func prProblemDetailsAreOneLinePerProblem() {
        let errors = [SessionSourceError(source: "gh", message: "pr view failed: example-org/example-repo#98"),
                      SessionSourceError(source: "gh", message: "pr view failed: example-org/example-repo#102")]
        #expect(PRCheckProblemsView.details(errors)
                == "gh: pr view failed: example-org/example-repo#98\ngh: pr view failed: example-org/example-repo#102")
    }
}
