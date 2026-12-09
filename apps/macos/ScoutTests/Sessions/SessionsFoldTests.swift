import Foundation
import Testing
@testable import Scout

/// The Sessions page opens on the sessions that need you, are running or are
/// waiting. The rest wait behind one line until the reader asks for them or
/// something points at one of them.
@Suite("Sessions fold")
struct SessionsFoldTests {
    private let now = SessionsFixture.now
    private let liveIDs = ["local_A", "local_R", "local_W"]
    private let tailIDs = ["local_C", "local_U", "local_Q", "cli:aaaaaaaa-0000-0000-0000-000000000007", "local_S"]

    private func split(_ index: SessionIndex, _ filter: SessionsFilter = SessionsFilter(),
                      selected: String? = nil, showsTail: Bool = false) -> SessionsFold {
        SessionsLayout.fold(index: index, filter: filter, now: now, selectedID: selected, showsTail: showsTail)
    }

    /// The fixture with its three live sessions parked instead.
    private func allIdle() throws -> SessionIndex {
        let parked: [String: Any] = ["state": "parked"]
        return try SessionsFixture.index(patching: Dictionary(uniqueKeysWithValues: liveIDs.map { ($0, parked) }))
    }

    // MARK: The split

    @Test func mixedStatesSplitIntoLiveAndTheRest() throws {
        let fold = split(try SessionsFixture.index())
        #expect(fold.live.map(\.id) == liveIDs)
        #expect(fold.live.map(\.state) == [.needsYou, .running, .waiting])
        #expect(fold.tail.map(\.id) == tailIDs)
        #expect(fold.tail.allSatisfy { !SessionsLayout.liveStates.contains($0.state) })
        #expect(fold.opened == nil && !fold.tailOpen)
        #expect(fold.nothingLiveSentence == nil)
        #expect(fold.tailLabel == "5 other sessions")
        #expect(fold.toggleTitle == "Show")
        #expect(fold.offersToggle)
    }

    @Test func sessionsTheViewOptionsHideAreNotCounted() throws {
        let index = try SessionsFixture.index()
        let byDefault = Set(split(index).tail.map(\.id))
        #expect(byDefault.isDisjoint(with: ["local_SR", "local_D", "local_M"]))
        var everything = SessionsFilter()
        everything.showScoutRuns = true
        everything.showRecentlyDone = true
        let shown = Set(split(index, everything).tail.map(\.id))
        // Scout's own run and the session finished inside the window join the
        // tail; the one finished days ago stays out.
        #expect(shown == Set(tailIDs).union(["local_SR", "local_D"]))
    }

    @Test func allIdleLeavesNoLiveCardsAndSaysSo() throws {
        let index = try allIdle()
        let fold = split(index)
        #expect(fold.live.isEmpty)
        #expect(fold.tail.count == liveIDs.count + tailIDs.count)
        #expect(fold.nothingLiveSentence == "Nothing needs you right now, and no session is working or waiting.")
        // Still folded: the sentence sits above the one line.
        #expect(fold.opened == nil)
        #expect(fold.tailLabel == "8 other sessions")
        // Not the page's empty state, which is for no sessions at all.
        #expect(SessionsLayout.emptyReason(index: index, filter: SessionsFilter(), now: now) == nil)
    }

    @Test func theSentenceNamesTheProjectWhenOneIsChosen() throws {
        var filter = SessionsFilter()
        filter.projectKey = "/Users/alex/code/other-repo"
        let fold = split(try allIdle(), filter)
        #expect(fold.live.isEmpty)
        #expect(fold.tail.count == 3)
        #expect(fold.nothingLiveSentence?.contains("in this project") == true)
        #expect(fold.opened == nil)
    }

    @Test func noSessionsAtAllIsLeftToTheEmptyState() throws {
        var object = try SessionsFixture.object()
        object["sessions"] = [[String: Any]]()
        let index = try SessionIndex.decode(SessionsFixture.encode(object))
        let fold = split(index, showsTail: true)
        #expect(fold.live.isEmpty && fold.tail.isEmpty)
        #expect(fold.opened == nil)
        #expect(fold.nothingLiveSentence == nil)
        #expect(SessionsLayout.emptyReason(index: index, filter: SessionsFilter(), now: now) == .noSessionsYet)
    }

    // MARK: Show and Hide

    @Test func theReaderShowsTheRestAndHidesItAgain() throws {
        let index = try SessionsFixture.index()
        let shown = split(index, showsTail: true)
        #expect(shown.opened == .byReader)
        #expect(shown.toggleTitle == "Hide" && shown.offersToggle)
        // The live cards are the same either way.
        #expect(shown.live.map(\.id) == liveIDs)
        #expect(split(index, showsTail: false).opened == nil)
    }

    // MARK: Something points into the tail

    @Test func aSelectionInTheTailOpensIt() throws {
        let index = try SessionsFixture.index()
        for id in ["local_S", "local_C"] {
            let fold = split(index, selected: id)
            #expect(fold.opened == .bySelection)
            #expect(fold.tailOpen && fold.offersToggle && fold.toggleTitle == "Hide")
            // Hiding it closes the pane too, or it would open again at once.
            #expect(fold.selectionAfterFolding(id) == nil)
        }
    }

    @Test func aSelectionOutsideTheTailLeavesItFolded() throws {
        let index = try SessionsFixture.index()
        // A live card, a session the view options hide, an id that is gone.
        for id in ["local_A", "local_D", "no-such-session"] {
            let fold = split(index, selected: id)
            #expect(fold.opened == nil)
            #expect(fold.selectionAfterFolding(id) == id)
        }
        #expect(split(index).selectionAfterFolding(nil) == nil)
    }

    @Test func aSearchHitInTheTailOpensIt() throws {
        let index = try SessionsFixture.index()
        var filter = SessionsFilter()
        filter.search = "w-trace"
        let onlyTail = split(index, filter)
        #expect(onlyTail.live.isEmpty && onlyTail.tail.map(\.id) == ["local_S"])
        #expect(onlyTail.opened == .bySearch)
        // Held open while the search is set: nothing to click, and it says why.
        #expect(!onlyTail.offersToggle)
        #expect(onlyTail.heldOpenNote != nil)
        #expect(onlyTail.tailLabel == "1 session")
        // The search explains the missing live cards; no second sentence.
        #expect(onlyTail.nothingLiveSentence == nil)

        filter.search = "OTHER-REPO"
        let both = split(index, filter)
        #expect(both.live.map(\.id) == ["local_W"])
        #expect(both.tail.count == 2 && both.opened == .bySearch)
        #expect(both.tailLabel == "2 other sessions")
    }

    @Test func aSearchThatOnlyHitsLiveSessionsHasNoTail() throws {
        var filter = SessionsFilter()
        filter.search = "export"
        let fold = split(try SessionsFixture.index(), filter, showsTail: true)
        #expect(fold.live.map(\.id) == ["local_R"])
        #expect(fold.tail.isEmpty && fold.opened == nil)
    }

    @Test func aStateChipForIdleSessionsOpensThem() throws {
        let index = try SessionsFixture.index()
        var filter = SessionsFilter()
        filter.states = [.parked]
        let parked = split(index, filter)
        #expect(parked.live.isEmpty && parked.tail.count == 4)
        #expect(parked.opened == .byStateFilter && !parked.offersToggle)
        #expect(parked.heldOpenNote != nil && parked.nothingLiveSentence == nil)

        filter.states = [.needsYou, .stale]
        let mixed = split(index, filter)
        #expect(mixed.live.map(\.id) == ["local_A"] && mixed.tail.map(\.id) == ["local_S"])
        #expect(mixed.tailLabel == "1 other session")

        filter.states = [.needsYou]
        let live = split(index, filter)
        #expect(live.live.map(\.id) == ["local_A"] && live.tail.isEmpty && live.opened == nil)
    }

    // MARK: What the board and table draw from a fold

    @Test func lanesHoldOnlyTheTailAndEverySessionShowsOnce() throws {
        let index = try SessionsFixture.index()
        let fold = split(index, showsTail: true)
        let rows = SessionsLayout.rows(for: fold.tail, in: index)
        #expect(rows.map(\.name) == ["Example Repo", "other-repo"])
        #expect(rows[0].active.map(\.id) == ["local_C", "local_U"])
        #expect(rows[0].stale.map(\.id) == ["local_S"])
        #expect(rows[1].active.map(\.id) == ["local_Q", "cli:aaaaaaaa-0000-0000-0000-000000000007"])
        let inLanes = rows.flatMap { $0.active + $0.stale + $0.done }.map(\.id)
        #expect(Set(inLanes).isDisjoint(with: liveIDs))
        #expect(fold.live.count + inLanes.count
                == SessionsLayout.visibleSessions(index: index, filter: SessionsFilter(), now: now).count)
    }

    @Test func theTableListsLiveRowsUntilTheRestIsShown() throws {
        let index = try SessionsFixture.index()
        #expect(SessionsLayout.tableRows(fold: split(index), in: index).map(\.id) == liveIDs)
        #expect(SessionsLayout.tableRows(fold: split(index, showsTail: true), in: index).map(\.id) == liveIDs + tailIDs)
        #expect(SessionsLayout.tableRows(fold: split(index, selected: "local_Q"), in: index).map(\.id) == liveIDs + tailIDs)
    }

    @Test func aPickedStaleOrDoneSessionNamesTheLanePillToOpen() throws {
        let index = try SessionsFixture.index()
        let stale = try #require(SessionsLayout.foldedGroup(of: "local_S", in: index))
        #expect(stale.lane == "/Users/alex/code/example-repo" && stale.state == .stale)
        let done = try #require(SessionsLayout.foldedGroup(of: "local_D", in: index))
        #expect(done.lane == "/Users/alex/code/example-repo" && done.state == .done)
        // A parked card is never behind a pill.
        #expect(SessionsLayout.foldedGroup(of: "local_C", in: index)?.lane == nil)
        #expect(SessionsLayout.foldedGroup(of: "no-such-session", in: index)?.lane == nil)
        #expect(SessionsLayout.foldedGroup(of: nil, in: index)?.lane == nil)
    }

    @Test func aSearchOpensALanesStaleAndDoneCards() {
        var filter = SessionsFilter()
        #expect(!SessionsLayout.opens(.stale, filter: filter))
        filter.search = "  "
        #expect(!SessionsLayout.opens(.stale, filter: filter))
        filter.search = "trace"
        #expect(SessionsLayout.opens(.stale, filter: filter) && SessionsLayout.opens(.done, filter: filter))
        #expect(!SessionsLayout.opens(.parked, filter: filter))
    }
}
