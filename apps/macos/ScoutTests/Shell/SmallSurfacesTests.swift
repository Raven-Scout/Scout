import Foundation
import Testing
@testable import Scout

/// The view-mode enums are persisted through `@SceneStorage`, so their raw
/// values are a compatibility contract with previously-saved scenes.
@Suite("View mode enums")
struct ViewModeEnumTests {

    @Test("Action Items view modes persist as list/board/topics and default to list")
    func actionItemsViewMode_contract() {
        #expect(ActionItemsViewMode.allCases.map(\.rawValue) == ["list", "board", "topics"])
        #expect(ActionItemsViewMode.default == .list)
        #expect(ActionItemsViewMode(rawValue: "board") == .board)
        #expect(ActionItemsViewMode(rawValue: "grid") == nil)
        #expect(ActionItemsViewMode.list.id == "list")
        #expect(ActionItemsViewMode.board.id == "board")
        #expect(ActionItemsViewMode.list.displayName == "List")
        #expect(ActionItemsViewMode.board.displayName == "Board")
        #expect(ActionItemsViewMode.topics.displayName == "Topics")
    }

    @Test("the page offers the List and the Board; a profile that says topics gets the List")
    func offeredViews() {
        #expect(ActionItemsViewMode.offeredCases == [.list, .board])
        #expect(ActionItemsViewMode.list.offered == .list)
        #expect(ActionItemsViewMode.board.offered == .board)
        #expect(ActionItemsViewMode.topics.offered == .list)
    }

    @Test("view modes are hashable so they key scene storage dictionaries")
    func viewModes_areHashable() {
        #expect(Set(ActionItemsViewMode.allCases).count == 3)
    }
}

@Suite("StaleScheduleError")
struct StaleScheduleErrorTests {

    @Test("the error says the schedule changed elsewhere, when, and to reload — without the file name")
    func describesTheConflict() {
        let loaded = Date(timeIntervalSince1970: 1_781_600_000)
        let modified = loaded.addingTimeInterval(120)
        let error = StaleScheduleError(loadedAt: loaded, modifiedAt: modified)

        let text = try? #require(error.errorDescription)
        #expect(text?.contains("changed outside the app") == true)
        #expect(text?.contains("schedule.yaml") == false)
        #expect(text?.contains("Reload") == true)
        #expect(text?.contains(modified.formatted(date: .omitted, time: .shortened)) == true)
        #expect(error.localizedDescription == error.errorDescription)
        #expect(error.loadedAt == loaded)
        #expect(error.modifiedAt == modified)
    }

    @Test("a schedule removed outside the app says so, without the file name")
    func describesRemoval() throws {
        let text = try #require(StaleScheduleError(loadedAt: Date(), modifiedAt: nil).errorDescription)
        #expect(text.contains("removed outside the app"))
        #expect(text.contains("Reload"))
        #expect(!text.contains("schedule.yaml"))
    }
}
