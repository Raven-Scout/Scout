import AppKit
import SwiftUI
import Testing
@testable import Scout

/// The remaining leaf views — board cards, schedule rows/cards, pills, and the
/// run row. Each is cheap to render and previously had zero execution.
@MainActor
@Suite("View smoke — leaves", .serialized)
struct LeafSmokeTests {

    static let vault = URL(fileURLWithPath: "/tmp/scout")

    // MARK: - Control Center rows

    @Test("a run row renders for every status, selected and not")
    func runRowRendersEveryStatus() {
        for status in RunStatus.allCases {
            for selected in [false, true] {
                ViewHost.render(
                    RunRow(run: Run.make(status: status), isSelected: selected),
                    size: CGSize(width: 420, height: 56))
            }
        }
    }

    @Test("a run row renders a manually-triggered run and one with a cost")
    func runRowRendersManualAndCostedRuns() {
        ViewHost.render(
            RunRow(run: Run.make(source: .manual, cost: 1.25)),
            size: CGSize(width: 420, height: 56))
        ViewHost.render(
            RunRow(run: Run.make(type: .manual, source: .retry)),
            size: CGSize(width: 420, height: 56))
    }

    // MARK: - Action items — preamble and board

    @Test("the preamble card renders collapsed and expanded")
    func preambleCardRenders() {
        for expanded in [false, true] {
            ViewHost.render(
                PreambleCard(
                    headline: "Three things need you today",
                    body: "Priya is waiting on the RFC, the tracing job is still red, "
                        + "and [[projects/the-demo]] needs a **decision** before Friday.",
                    defaultExpanded: expanded),
                size: CGSize(width: 800, height: 200))
        }
    }

    @Test("the preamble card renders with an empty body")
    func preambleCardRendersEmptyBody() {
        ViewHost.render(
            PreambleCard(headline: "Nothing pressing", body: "", defaultExpanded: true),
            size: CGSize(width: 800, height: 120))
    }

    @Test("a board card renders for every kind")
    func boardCardRendersEveryKind() {
        for kind in [ActionSection.Kind.urgent, .todo, .watching, .personal,
                     .focus, .meetings, .done, .digest, .neutral] {
            ViewHost.render(
                BoardCardView(task: SmokeFixtures.task(), kind: kind, scoutDirectory: Self.vault),
                size: CGSize(width: 280, height: 160))
        }
    }

    @Test("a board card renders a done and a snoozed task")
    func boardCardRendersDoneAndSnoozed() {
        ViewHost.render(
            BoardCardView(task: SmokeFixtures.task(done: true), kind: .done, scoutDirectory: Self.vault),
            size: CGSize(width: 280, height: 160))
        ViewHost.render(
            BoardCardView(
                task: SmokeFixtures.task(
                    snoozedUntil: SmokeFixtures.day.addingTimeInterval(86_400)),
                kind: .todo, scoutDirectory: Self.vault),
            size: CGSize(width: 280, height: 160))
    }

    @Test("a board card and the board render compact and with every field flipped")
    func boardRendersDisplayOptions() {
        let task = SmokeFixtures.task(
            comments: SmokeFixtures.comments, deepLinks: SmokeFixtures.deepLinks,
            snoozedUntil: SmokeFixtures.day.addingTimeInterval(86_400))
        let flipped = ActionItemsDisplay.Fields(refs: false, snooze: false, comments: true)
        ViewHost.render(
            BoardCardView(task: task, kind: .todo, scoutDirectory: Self.vault, density: .compact, fields: flipped),
            size: CGSize(width: 280, height: 160))
        let sections = [SmokeFixtures.section(kind: .urgent), SmokeFixtures.section(kind: .todo)]
        ViewHost.render(
            BoardView(columns: ActionBoardColumn.columns(from: sections, sort: .alphabetical),
                      scoutDirectory: Self.vault, density: .compact, fields: flipped),
            size: CGSize(width: 1200, height: 700))
    }

    @Test("the board renders populated and empty")
    func boardRenders() {
        let sections = [
            SmokeFixtures.section(kind: .urgent),
            SmokeFixtures.section(kind: .todo),
            SmokeFixtures.section(kind: .watching),
            SmokeFixtures.section(kind: .done),
        ]
        ViewHost.render(BoardView(sections: sections, scoutDirectory: Self.vault), size: CGSize(width: 1200, height: 700))
        ViewHost.render(BoardView(sections: [], scoutDirectory: Self.vault), size: CGSize(width: 1200, height: 400))
    }

    // MARK: - Schedules list

    @Test("the schedules list renders, with and without a new unsaved schedule, and with none")
    func schedulesListRenders() {
        var selected: String? = "morning-briefing"
        let binding = Binding(get: { selected }, set: { selected = $0 })
        let now = Date()
        let agenda = SchedulesAgenda.compose(slots: SmokeFixtures.slots, now: now)
        ViewHost.render(
            SchedulesList(agenda: agenda, newDraftSlot: nil, selectedSlotKey: binding, now: now),
            size: CGSize(width: 900, height: 500))
        ViewHost.render(
            SchedulesList(agenda: agenda, newDraftSlot: SmokeFixtures.slot(key: "new-slot-1"),
                          selectedSlotKey: binding, now: now),
            size: CGSize(width: 520, height: 500))
        ViewHost.render(
            SchedulesList(agenda: SchedulesAgenda.compose(slots: [], now: now), newDraftSlot: nil,
                          selectedSlotKey: binding, now: now),
            size: CGSize(width: 900, height: 200))
    }

    @Test("a schedule row renders for every type, next, selected and narrow")
    func schedulesListRowRendersEveryType() {
        for type in [SlotType.briefing, .consolidation, .dreaming, .research, .manual] {
            let row = SchedulesAgenda.Row(slot: SmokeFixtures.slot(type: type), nextStart: Date().addingTimeInterval(1800))
            ViewHost.render(SchedulesListRow(row: row, isNext: true, note: "in 30 min"),
                            size: CGSize(width: 900, height: 40))
            ViewHost.render(
                SchedulesListRow(row: row, isSelected: true, layout: SchedulesRowLayout(available: 480)),
                size: CGSize(width: 480, height: 40))
        }
    }

    // MARK: - CardStyle bridge

    @Test("the legacy CardStyle bridge routes to the design system")
    func cardStyleBridgesToDesignSystem() {
        #expect(CardStyle.cornerRadius == 8)
        #expect(CardStyle.chipCornerRadius == 5)
        for kind in [ActionSection.Kind.urgent, .todo, .watching, .personal,
                     .focus, .meetings, .done, .digest, .neutral] {
            #expect(CardStyle.accent(kind) == DS.priorityColor(kind))
        }
    }
}
