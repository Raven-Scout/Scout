import Foundation
import Testing
@testable import Scout

/// The page's sentences: why a row is there, in plain words worked out from
/// what the session and its pull request record.
@Suite("SessionsWording")
struct SessionsWordingTests {
    private let now = SessionsFixture.now
    private let home = "/Users/alex"

    /// An open pull request that asks for nothing, with some fields replaced.
    private func pr(_ overrides: [String: Any] = [:]) -> [String: Any] {
        var pr: [String: Any] = [
            "number": 98, "repo": "example-org/example-repo",
            "url": "https://github.com/example-org/example-repo/pull/98",
            "state": "OPEN", "is_draft": false, "review_decision": "", "review_requested": false,
            "checks": "passing", "merge_state": "BLOCKED",
            "fetched_at": "2026-09-15T11:55:00Z", "stale": false, "updated_at": "2026-09-15T10:00:00Z",
        ]
        for (key, value) in overrides { pr[key] = value }
        return pr
    }

    private func question() -> [String: Any] {
        ["path": "/Users/alex/.claude/projects/example/transcript.jsonl", "first_prompt": "Sketch the settings page.",
         "files_touched": [String](), "tool_calls": 3,
         "last_turn": ["at": "2026-09-15T10:00:00Z", "kind": "question"], "mtime_ns": 1]
    }

    private func session(_ id: String, _ patch: [String: Any] = [:]) throws -> AgentSession {
        try #require(SessionsFixture.session(id, in: SessionsFixture.index(patching: [id: patch])))
    }

    private func why(_ id: String, _ patch: [String: Any] = [:]) throws -> String? {
        SessionsWording.why(try session(id, patch), now: now)
    }

    // MARK: Why a session needs you

    @Test func aQuestionAndAPullRequestThatNeedsADecisionAreBothSaid() throws {
        #expect(try why("local_A") == "Claude asked you a question. Pull request #98: changes requested, checks failing.")
        #expect(SessionsWording.isAboutPullRequest(try session("local_A"), now: now))
    }

    @Test func eachPullRequestReasonHasItsOwnWords() throws {
        #expect(try why("local_A", ["pr": pr(["merge_state": "CLEAN"])])
                == "Claude asked you a question. Pull request #98: ready to merge.")
        #expect(try why("local_A", ["pr": pr(["merge_state": "CLEAN", "review_decision": "APPROVED", "checks": "none"])])
                == "Claude asked you a question. Pull request #98: ready to merge.")
        #expect(try why("local_A", ["pr": pr(["merge_state": "DIRTY"])])
                == "Claude asked you a question. Pull request #98: merge conflict.")
        #expect(try why("local_A", ["pr": pr(["checks": "failing"]), "transcript": NSNull()])
                == "Pull request #98: checks failing.")
        // Approved but its checks still run: nothing to decide yet.
        let pending = pr(["merge_state": "CLEAN", "review_decision": "APPROVED", "checks": "pending"])
        #expect(try why("local_A", ["pr": pending]) == "Claude asked you a question.")
        #expect(!SessionsWording.isAboutPullRequest(try session("local_A", ["pr": pending]), now: now))
    }

    @Test func aReasonThisBuildDoesNotKnowIsShownAsASentence() throws {
        let unknown: [String: Any] = ["pr": NSNull(), "transcript": NSNull(), "state_reasons": ["something new came up"]]
        #expect(try why("local_A", unknown) == "Something new came up.")
        let none: [String: Any] = ["pr": NSNull(), "transcript": NSNull(), "state_reasons": [String]()]
        #expect(try why("local_A", none) == nil)
    }

    // MARK: What a session is waiting for

    @Test func aReviewWaitIsCountedInDaysFromThePullRequest() throws {
        #expect(try why("local_W") == "Pull request #77: waiting 5 days for review.")
        let review: [String: Any] = ["number": 77, "review_decision": "REVIEW_REQUIRED", "review_requested": true]
        var today = review
        today["checks"] = "pending"
        #expect(try why("local_W", ["pr": pr(today)]) == "Pull request #77: waiting for review, checks running.")
        var yesterday = review
        yesterday["updated_at"] = "2026-09-14T10:00:00Z"
        #expect(try why("local_W", ["pr": pr(yesterday)]) == "Pull request #77: waiting 1 day for review.")
        #expect(try why("local_W", ["pr": pr(["number": 77, "checks": "pending"])]) == "Pull request #77: checks running.")
    }

    // MARK: Nothing to explain

    @Test func workingPausedIdleAndFinishedSessionsSayNothing() throws {
        for id in ["local_R", "local_C", "local_U", "local_S", "local_D", "local_M"] {
            #expect(try why(id) == nil, "\(id)")
            #expect(!SessionsWording.isAboutPullRequest(try session(id), now: now), "\(id)")
        }
    }

    // MARK: Drafts

    @Test func aDraftPullRequestIsNeverAReasonAndNeverMentioned() throws {
        let draft = try session("local_Q")
        #expect(draft.pr?.isDraft == true && draft.livePR == nil)
        let asked = try session("local_Q", ["state": "needs_you", "transcript": question()])
        #expect(SessionsWording.why(asked, now: now) == "Claude asked you a question.")
        #expect(!SessionsWording.isAboutPullRequest(asked, now: now))
        #expect(SessionsWording.outOfDateNote(asked, now: now) == nil)
        let waiting = try session("local_Q", ["state": "waiting", "state_reasons": [String]()])
        #expect(SessionsWording.why(waiting, now: now) == nil)
        #expect(!SessionsWording.isAboutPullRequest(waiting, now: now))
    }

    @Test func aMergedOrUnknownPullRequestIsNotLive() throws {
        #expect(try session("local_M").livePR == nil)
        #expect(try session("local_U").livePR == nil)
        #expect(try session("local_A").livePR?.number == 98)
    }

    // MARK: Out-of-date pull requests

    @Test func anOldPullRequestStatusIsFlaggedOnTheRowItExplains() throws {
        #expect(SessionsWording.outOfDateNote(try session("local_A"), now: now) == nil)
        var old = try #require(try SessionsFixture.rawSession("local_A")["pr"] as? [String: Any])
        old["stale"] = true
        #expect(SessionsWording.outOfDateNote(try session("local_A", ["pr": old]), now: now)
                == "Pull request status may be out of date.")
        // Not on a row whose sentence isn't about the pull request.
        #expect(SessionsWording.outOfDateNote(try session("local_R", ["pr": pr(["stale": true])]), now: now) == nil)
    }

    // MARK: A row's second line

    @Test func aRowSaysItsProjectAndHowLongAgo() throws {
        let page = SessionsPage(index: try SessionsFixture.index(), home: home)
        #expect(SessionsWording.meta(for: try #require(page.needsYou.first), now: now) == "Example Repo · 1 h ago")
        #expect(SessionsWording.meta(for: try #require(page.waiting.first), now: now) == "other-repo · 1 day ago")
        // A working row is always seconds old: the project is enough.
        #expect(SessionsWording.meta(for: try #require(page.working.first), now: now) == "Example Repo")
    }

    @Test func aRowNamesItsStarterAndAWorkingRowItsHelpers() throws {
        let running: [String: Any] = ["state": "running", "last_activity_at": "2026-09-15T11:59:50Z"]
        let needs: [String: Any] = ["state": "needs_you"]
        let started = SessionsPage(index: try SessionsFixture.index(patching: ["local_C": needs]), home: home)
        #expect(SessionsWording.meta(for: try #require(started.needsYou.first { $0.id == "local_C" }), now: now)
                == "Example Repo · 12 min ago · started by \u{201C}Fix the parser\u{201D}")

        let oneHelper = SessionsPage(index: try SessionsFixture.index(patching: ["local_C": running]), home: home)
        #expect(SessionsWording.meta(for: try #require(oneHelper.working.first), now: now)
                == "Example Repo · needs you · 1 helper session working")

        var underRunning = running
        underRunning["parent_session_id"] = "local_R"
        var alsoUnderRunning = underRunning
        alsoUnderRunning["last_activity_at"] = "2026-09-15T11:30:00Z"
        let twoHelpers = SessionsPage(
            index: try SessionsFixture.index(patching: ["local_C": underRunning, "local_U": alsoUnderRunning]), home: home)
        #expect(SessionsWording.meta(for: try #require(twoHelpers.working.first), now: now)
                == "Example Repo · working now · 2 helper sessions working")
    }

    // MARK: The detail pane

    @Test func theStateLineSaysStateAgeAndWhereItIsStillOpen() throws {
        #expect(SessionsWording.stateLine(try session("local_A"), now: now)
                == "Needs you · last active 1 h ago · still open in Claude")
        let terminalOnly = "cli:aaaaaaaa-0000-0000-0000-000000000007"
        #expect(SessionsWording.stateLine(try session(terminalOnly), now: now) == "Paused · last active 3 h ago")
        #expect(SessionsWording.stateLine(try session(terminalOnly, ["is_open": true]), now: now)
                == "Paused · last active 3 h ago · still open in a terminal")
        #expect(SessionsWording.stateLine(try session("local_S"), now: now) == "Idle · last active 6 days ago")
    }

    @Test func aPullRequestsStatusReadsInWords() throws {
        func status(_ id: String) throws -> String? { try session(id).pr.map(SessionsWording.status) }
        #expect(try status("local_A") == "Open, changes requested, checks failing")
        #expect(try status("local_R") == "Open, waiting for review, checks passing")
        #expect(try status("local_Q") == "Draft, checks running")
        #expect(try status("local_U") == "Status not known yet")
        #expect(try status("local_M") == "Merged")
        #expect(try session("local_A", ["pr": pr(["merge_state": "DIRTY", "review_requested": true])]).pr
            .map(SessionsWording.status) == "Open, waiting for review, checks passing, merge conflict")
        #expect(try session("local_A", ["pr": pr(["state": "CLOSED"])]).pr.map(SessionsWording.status) == "Closed")
    }

    // MARK: States

    @Test func everyStateHasItsOwnPlainWords() {
        let words = AgentSessionState.allCases.map(\.words)
        #expect(Set(words).count == AgentSessionState.allCases.count)
        #expect(AgentSessionState.running.words == "working now" && AgentSessionState.running.label == "Working now")
        #expect(AgentSessionState.waiting.label == "Waiting on GitHub")
        #expect(AgentSessionState.parked.words == "paused" && AgentSessionState.stale.words == "idle")
        #expect(AgentSessionState.done.label == "Finished")
    }

    @Test func aSessionOnlyEverRunInATerminalIsNotInClaudesApp() throws {
        #expect(try session("local_A").isInClaudeApp)
        #expect(!(try session("cli:aaaaaaaa-0000-0000-0000-000000000007").isInClaudeApp))
    }

    // MARK: Plain words

    @Test func noRowShowsTheEnginesOwnReasonText() throws {
        let running: [String: Any] = ["state": "running"]
        let page = SessionsPage(index: try SessionsFixture.index(patching: ["local_C": running]), home: home)
        for row in SessionsSection.allCases.flatMap({ page.rows(in: $0) }) {
            let text = [SessionsWording.meta(for: row, now: now), SessionsWording.why(row.session, now: now) ?? ""]
                .joined(separator: " ")
            for term in ["PR #", "CI ", "awaiting", "ended on", "idle", "parked", "stale", "/Users/", "local_", "claude/"] {
                #expect(!text.contains(term), "\(row.id) says \(term): \(text)")
            }
        }
    }
}
