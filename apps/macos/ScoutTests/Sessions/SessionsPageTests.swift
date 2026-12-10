import Foundation
import Testing
@testable import Scout

/// What the Sessions page lists: the sessions that need you, then the ones
/// working, then the ones waiting on GitHub, and nothing else.
@Suite("SessionsPage")
struct SessionsPageTests {
    private let home = "/Users/alex"
    private let running: [String: Any] = ["state": "running", "last_activity_at": "2026-09-15T11:59:50Z"]
    private let parked: [String: Any] = ["state": "parked"]

    private func page(_ patches: [String: [String: Any]] = [:]) throws -> SessionsPage {
        SessionsPage(index: try SessionsFixture.index(patching: patches), home: home)
    }

    private func ids(_ rows: [SessionsPageRow]) -> [String] { rows.map(\.id) }

    // MARK: Sections

    @Test func thePageIsNeedsYouThenWorkingThenWaiting() throws {
        let page = try page()
        #expect(page.sections == [.needsYou, .working, .waiting])
        #expect(page.sections.map(\.title) == ["Needs you", "Working now", "Waiting on GitHub"])
        #expect(ids(page.needsYou) == ["local_A"])
        #expect(ids(page.working) == ["local_R"])
        #expect(ids(page.waiting) == ["local_W"])
        #expect(page.needsYou.map(\.section) == [.needsYou])
        #expect(page.working.map(\.section) == [.working])
        #expect(page.waiting.map(\.section) == [.waiting])
        #expect(SessionsSection.allCases.map { page.headingNote(for: $0) } == ["1", "1", "1"])
        #expect(page.summary == "1 needs you · 1 working · 1 waiting on GitHub")
    }

    @Test func pausedIdleAndFinishedSessionsAreNotOnThePage() throws {
        let page = try page()
        let listed = Set(SessionsSection.allCases.flatMap { ids(page.rows(in: $0)) })
        #expect(listed == ["local_A", "local_R", "local_W"])
    }

    @Test func scoutsOwnRunsAndArchivedSessionsNeverGetARow() throws {
        let needs: [String: Any] = ["state": "needs_you"]
        let page = try page(["local_SR": needs, "local_D": running])
        #expect(ids(page.needsYou) == ["local_A"])
        #expect(ids(page.working) == ["local_R"])
        #expect(page.workingSessions == 1)
    }

    @Test func theNeedsYouSectionIsTheSidebarBadge() throws {
        let needs: [String: Any] = ["state": "needs_you"]
        let variants: [[String: [String: Any]]] = [
            [:], ["local_U": needs, "local_SR": needs, "local_D": needs], ["local_A": parked],
        ]
        for patches in variants {
            let index = try SessionsFixture.index(patching: patches)
            #expect(SessionsPage(index: index, home: home).needsYou.count == SessionsLayout.needsYouCount(in: index))
        }
    }

    @Test func eachSectionListsTheMostRecentlyActiveFirst() throws {
        let needs: [String: Any] = ["state": "needs_you"]
        let waiting: [String: Any] = ["state": "waiting"]
        let page = try page(["local_U": needs, "local_Q": waiting])
        #expect(ids(page.needsYou) == ["local_U", "local_A"])     // 30 min ago, then 1 h ago
        #expect(ids(page.waiting) == ["local_Q", "local_W"])      // 2 h ago, then yesterday
        #expect(page.summary == "2 need you · 1 working · 2 waiting on GitHub")
    }

    @Test func aSectionWithNothingInItIsOnlyDrawnWhenItIsNeedsYou() throws {
        let noneNeedYou = try page(["local_A": parked])
        #expect(noneNeedYou.sections == [.needsYou, .working, .waiting])
        #expect(noneNeedYou.headingNote(for: .needsYou) == nil)
        #expect(noneNeedYou.summary == "1 working · 1 waiting on GitHub")
        let onlyWaiting = try page(["local_A": parked, "local_R": parked])
        #expect(onlyWaiting.sections == [.needsYou, .waiting])
        let nothing = try page(["local_A": parked, "local_R": parked, "local_W": parked])
        #expect(nothing.isEmpty && nothing.sections.isEmpty && nothing.summary == nil)
    }

    // MARK: Helpers fold under the session that started them

    @Test func aWorkingHelperIsCountedOnItsStartersRow() throws {
        // local_C was started by local_A, which needs you.
        let page = try page(["local_C": running])
        #expect(ids(page.working) == ["local_A", "local_R"])
        #expect(page.working.map(\.helpersWorking) == [1, 0])
        // The starter is still listed where it needs you.
        #expect(ids(page.needsYou) == ["local_A"])
        #expect(page.workingSessions == 2)
        #expect(page.headingNote(for: .working) == "2")
        #expect(page.summary == "1 needs you · 2 working · 1 waiting on GitHub")
    }

    // MARK: The keyboard

    @MainActor @Test func theArrowsWalkTheRowsAsDrawn() throws {
        let page = try page()
        #expect(SessionsSectionsView.keyboardOrder(page) == ["local_A", "local_R", "local_W"])
        #expect(SessionsSectionsView.name(of: "local_W", in: page)
                == page.waiting.first?.session.displayTitle)
        #expect(SessionsSectionsView.name(of: "gone", in: page) == nil)
    }

    /// local_A needs you and its helper works, so it is drawn twice. The
    /// arrows stop on it once, and its first copy is the one the keyboard
    /// rings and scrolls to.
    @MainActor @Test func aSessionDrawnTwiceIsOneStopForTheArrows() throws {
        let page = try page(["local_C": running])
        #expect(ids(page.needsYou) == ["local_A"])
        #expect(ids(page.working) == ["local_A", "local_R"])
        #expect(SessionsSectionsView.keyboardOrder(page) == ["local_A", "local_R", "local_W"])
        #expect(SessionsSectionsView.keyboardSection(of: "local_A", in: page) == .needsYou)
        #expect(SessionsSectionsView.keyboardSection(of: "local_R", in: page) == .working)
        #expect(SessionsSectionsView.keyboardSection(of: "gone", in: page) == nil)
        #expect(SessionsSectionsView.name(of: "local_A", in: page) == page.needsYou.first?.session.displayTitle)
    }

    @Test func theHeadingCountsSessionsAndRowsWhenTheyDiffer() throws {
        var second = running
        second["parent_session_id"] = "local_A"
        second["last_activity_at"] = "2026-09-15T11:30:00Z"
        let page = try page(["local_C": running, "local_U": second])
        #expect(ids(page.working) == ["local_A", "local_R"])
        #expect(page.working.first?.helpersWorking == 2)
        #expect(page.workingSessions == 3)
        #expect(page.headingNote(for: .working) == "3 sessions in 2 rows")
        #expect(page.summary == "1 needs you · 3 working · 1 waiting on GitHub")
    }

    @Test func aWorkingStarterAndItsHelperAreOneRow() throws {
        var helper = running
        helper["parent_session_id"] = "local_R"
        let page = try page(["local_C": helper])
        #expect(ids(page.working) == ["local_R"])
        #expect(page.working.first?.helpersWorking == 1)
        #expect(page.headingNote(for: .working) == "2 sessions in 1 row")
    }

    @Test func aHelperWhoseStarterCannotBeListedGetsItsOwnRow() throws {
        for starter in ["local_SR", "local_D", "local_gone"] {
            var helper = running
            helper["parent_session_id"] = starter
            let page = try page(["local_C": helper])
            #expect(ids(page.working) == ["local_C", "local_R"], "started by \(starter)")
            #expect(page.working.allSatisfy { $0.helpersWorking == 0 && $0.startedBy == nil })
        }
    }

    @Test func aRowNamesTheSessionThatStartedIt() throws {
        let needs: [String: Any] = ["state": "needs_you"]
        let row = try #require(try page(["local_C": needs]).needsYou.first { $0.id == "local_C" })
        #expect(row.startedBy == "Fix the parser")
    }

    @Test func sessionsThatNameEachOtherAsStarterStillEnd() throws {
        var a = running
        a["parent_session_id"] = "local_C"
        let page = try page(["local_A": a, "local_C": running])
        #expect(page.workingSessions == 3)
        #expect(!page.working.isEmpty)
    }

    // MARK: A session that changes state moves between sections

    @Test func aSessionThatChangesStateMovesSectionAndKeepsItsRowIdentity() throws {
        let before = try page()
        let needs: [String: Any] = ["state": "needs_you"]
        let after = try page(["local_R": needs])
        #expect(ids(before.working) == ["local_R"] && !ids(before.needsYou).contains("local_R"))
        #expect(ids(after.needsYou) == ["local_R", "local_A"])
        #expect(after.working.isEmpty)
        // Same ids on the page before and after: the list moves a row, it
        // doesn't rebuild.
        let allBefore = Set(SessionsSection.allCases.flatMap { ids(before.rows(in: $0)) })
        let allAfter = Set(SessionsSection.allCases.flatMap { ids(after.rows(in: $0)) })
        #expect(allBefore == allAfter)
        #expect(after.sections == [.needsYou, .waiting])
    }

    // MARK: What the page shows under its title

    @Test func beforeTheListIsReadThePageClaimsNothing() {
        #expect(SessionsPageContent.resolve(index: nil, hasProblem: false, hasRefreshed: false, home: home) == .reading)
    }

    @Test func aListThatCannotBeReadIsUnavailableNotEmpty() {
        #expect(SessionsPageContent.resolve(index: nil, hasProblem: true, hasRefreshed: false, home: home) == .unavailable)
    }

    @Test func liveSessionsShowWhetherOrNotTheListIsFresh() throws {
        let index = try SessionsFixture.index()
        let expected = SessionsPageContent.sessions(SessionsPage(index: index, home: home))
        for (problem, refreshed) in [(false, false), (false, true), (true, false), (true, true)] {
            #expect(SessionsPageContent.resolve(index: index, hasProblem: problem, hasRefreshed: refreshed, home: home)
                    == expected)
        }
    }

    @Test func nothingLiveIsOnlySaidOnceTheListHasBeenReadThisLaunch() throws {
        let idle = try SessionsFixture.index(patching: ["local_A": parked, "local_R": parked, "local_W": parked])
        // The copy an earlier launch saved proves nothing about now.
        #expect(SessionsPageContent.resolve(index: idle, hasProblem: false, hasRefreshed: false, home: home) == .reading)
        #expect(SessionsPageContent.resolve(index: idle, hasProblem: false, hasRefreshed: true, home: home)
                == .nothingLive("Nothing needs you right now, and no session is working or waiting."))
    }

    @Test func afterAFailedReadTheSentenceSpeaksForTheOldList() throws {
        let idle = try SessionsFixture.index(patching: ["local_A": parked, "local_R": parked, "local_W": parked])
        for refreshed in [false, true] {
            #expect(SessionsPageContent.resolve(index: idle, hasProblem: true, hasRefreshed: refreshed, home: home)
                    == .nothingLive("When Scout last read your sessions, nothing needed you and none was working or waiting."))
        }
    }

    @MainActor
    @Test func theTitleLineCountsOnlyWhenThereAreSessions() throws {
        let page = try page()
        #expect(SessionsView.summary(of: .sessions(page)) == "1 needs you · 1 working · 1 waiting on GitHub")
        #expect(SessionsView.summary(of: .reading) == nil)
        #expect(SessionsView.summary(of: .unavailable) == nil)
        #expect(SessionsView.summary(of: .nothingLive(SessionsPageContent.nothingLiveNow)) == nil)
        #expect(SessionsHeader.line(summary: nil, staleNote: nil) == nil)
        #expect(SessionsHeader.line(summary: "1 needs you", staleNote: nil) == "1 needs you")
        #expect(SessionsHeader.line(summary: "1 needs you", staleNote: "Last read 12 min ago")
                == "1 needs you · Last read 12 min ago")
        #expect(SessionsHeader.line(summary: nil, staleNote: "Last read 12 min ago") == "Last read 12 min ago")
    }

    // MARK: The banner

    @MainActor
    @Test func aFailedReadSaysSoPlainlyWithAndWithoutAList() throws {
        let stale = try #require(SessionsView.problem(availability: .ok, lastError: "exited 1: boom", unreadable: 0))
        #expect(stale.title == "Couldn't refresh the session list")
        #expect(stale.impact == "The list may be out of date.")
        #expect(stale.details == "exited 1: boom")
        let none = try #require(SessionsView.problem(availability: .ok, lastError: "exited 1: boom",
                                                     unreadable: 0, hasList: false))
        #expect(none.severity == .error)
        #expect(none.title == "Couldn't read your Claude sessions")
        #expect(none.impact == "There is no list to show.")
        #expect(!none.title.contains("boom") && none.details == "exited 1: boom")
        let schema = try #require(SessionsView.problem(availability: .unsupportedSchema(9), lastError: nil,
                                                       unreadable: 0, hasList: false))
        #expect(schema.impact == "There is no list to show until Scout is updated.")
    }
}
