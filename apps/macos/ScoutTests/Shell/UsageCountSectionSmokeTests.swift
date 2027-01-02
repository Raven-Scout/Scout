import SwiftUI
import Testing
@testable import Scout

/// The usage count's switch (Settings ▸ General and setup's last step) and Today's one question render in every
/// state, against a `RuleBasedRunner`: nothing shells out, and drawing them never stores an answer.
@MainActor
@Suite("Usage count — smoke", .serialized)
struct UsageCountSectionSmokeTests {
    @Test(arguments: ["unanswered", "do_not_track", "said_no", "on", "on_and_sent"])
    func rendersEveryStateWithoutAnswering(_ name: String) async throws {
        let runner = try UsageCountTests.runner(name)
        let svc = UsageCountTests.service(runner)
        await svc.refresh()
        #expect(svc.status != nil)
        ViewHost.render(UsageCountPanel(service: svc))
        ViewHost.render(UsageCountQuestionBanner(service: svc))
        #expect(runner.calls(to: "scoutctl").allSatisfy { $0 == ["telemetry", "status", "--json"] })
    }

    @Test func rendersWithoutAnEngine() async {
        let svc = UsageCountTests.service(RuleBasedRunner(), scoutctl: nil)
        await svc.refresh()
        ViewHost.render(UsageCountPanel(service: svc))
        ViewHost.render(UsageCountQuestionBanner(service: svc))
        #expect(svc.lastError != nil)
    }
}
