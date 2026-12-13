import Foundation
import SwiftUI
import Testing
@testable import Scout

/// The Schedules list's rows: the order the arrow keys walk, what VoiceOver
/// reads, the one warning line that links to Health, and how a row gives up
/// its description when the list is narrow.

private func slot(_ key: String, at time: String, days: [String] = ["Mon", "Tue", "Wed", "Thu", "Fri"],
                  type: SlotType = .consolidation) -> Slot {
    Slot(key: key, type: type, runner: "run-scout.sh", firesAtLocal: time, weekdays: days,
         missedWindowHours: 4, onMiss: .fire, cooldownMinutes: 60)
}

private var utc: Calendar {
    var calendar = Calendar(identifier: .gregorian)
    calendar.timeZone = TimeZone(identifier: "UTC")!
    return calendar
}

/// Thursday 1 January 1970, 09:00 UTC.
private let now = Date(timeIntervalSince1970: 9 * 3600)

@Suite("Schedules — the list's rows")
@MainActor
struct SchedulesListTests {
    static let agenda = SchedulesAgenda.compose(
        slots: [slot("evening-review", at: "19:00"), slot("morning-briefing", at: "08:00", type: .briefing),
                slot("midday-review", at: "11:00")],
        now: now, calendar: utc)

    @Test("the arrow keys walk the rows as drawn: a new, unsaved schedule first, then by next start")
    func keyboardOrder() {
        #expect(SchedulesList.keyboardOrder(agenda: Self.agenda, newDraftSlot: nil)
                == ["midday-review", "evening-review", "morning-briefing"])
        let draft = SchedulesView.makeNewDraftSlot(key: "new-slot-1")
        #expect(SchedulesList.keyboardOrder(agenda: Self.agenda, newDraftSlot: draft)
                == ["new-slot-1", "midday-review", "evening-review", "morning-briefing"])
        #expect(SchedulesList.keyboardOrder(agenda: SchedulesAgenda.compose(slots: [], now: now), newDraftSlot: nil).isEmpty)
    }

    @Test("VoiceOver hears each row's name as the keys reach it; the unsaved one is a new schedule, never its stand-in")
    func announcedNames() {
        let draft = SchedulesView.makeNewDraftSlot(key: "new-slot-1")
        #expect(SchedulesList.name(of: "morning-briefing", agenda: Self.agenda, newDraftSlot: draft)
                == DisplayName.slotKey("morning-briefing"))
        #expect(SchedulesList.name(of: "new-slot-1", agenda: Self.agenda, newDraftSlot: draft) == "New schedule")
        #expect(SchedulesList.name(of: "gone", agenda: Self.agenda, newDraftSlot: nil) == nil)
    }

    @Test("a row reads as its name, time, what it does and when; never a key or a file word")
    func rowAccessibilityLabel() {
        let next = SchedulesListRow.accessibilityLabel(
            name: "Midday review", time: "11:00", what: "catches up on changes", note: "in 2 h", isNext: true,
            weekdays: ["Mon", "Tue", "Wed", "Thu", "Fri"])
        #expect(next == "Midday review, 11:00, next, catches up on changes, in 2 h, Runs Monday, Tuesday, Wednesday, Thursday, Friday")
        // The days are said once, in full, not also as the row's short note.
        let later = SchedulesListRow.accessibilityLabel(
            name: "Weekend briefing", time: "08:30", what: "today's action items", note: "weekends", isNext: false,
            weekdays: ["Sat", "Sun"])
        #expect(later == "Weekend briefing, 08:30, today's action items, Runs Saturday, Sunday")
        let plain = SchedulesListRow.accessibilityLabel(
            name: "Odd job", time: "17:00", what: "", note: nil, isNext: false, weekdays: [])
        #expect(plain == "Odd job, 17:00, No run days")
    }

    @Test("the saved schedules holding unsaved edits are marked; a draft for one that is gone is not")
    func unsavedKeys() {
        let drafts = SlotDraftStore()
        let morning = slot("morning-briefing", at: "08:00", type: .briefing)
        let midday = slot("midday-review", at: "11:00")
        #expect(SchedulesView.unsavedKeys([morning, midday], drafts: drafts).isEmpty)
        var edited = SlotDraft(from: morning)
        edited.cooldownMinutes = 90
        drafts.update(edited, baseline: morning, for: morning.key)
        #expect(SchedulesView.unsavedKeys([morning, midday], drafts: drafts) == ["morning-briefing"])
        #expect(SchedulesView.unsavedKeys([midday], drafts: drafts).isEmpty)
        // Typed back to what is saved: nothing left to mark.
        drafts.update(SlotDraft(from: morning), baseline: morning, for: morning.key)
        #expect(SchedulesView.unsavedKeys([morning, midday], drafts: drafts).isEmpty)
    }
}

@Suite("Schedules — a schedule's warning links to Health")
@MainActor
struct SlotWarningLinkTests {
    private func warning(_ text: String, _ severity: Problem.Severity = .warning) -> RunOutcomeDisplay.SlotWarning {
        RunOutcomeDisplay.SlotWarning(text: text, severity: severity, id: "slot.example:\(text)")
    }

    @Test("one line whatever the count: the most serious finding and how many more Health lists")
    func oneLine() {
        #expect(SlotWarningLink.text([]) == "")
        #expect(SlotWarningLink.text([warning("Hasn't run for 3 days")]) == "Hasn't run for 3 days")
        #expect(SlotWarningLink.text([warning("Stopped early", .error), warning("Hasn't run for 3 days")])
                == "Stopped early, and 1 more")
        #expect(SlotWarningLink.text([warning("a", .error), warning("b"), warning("c")]) == "a, and 2 more")
    }

    @Test("the link renders with none, one and several warnings")
    func renders() {
        for warnings in [[], [warning("Hasn't run for 3 days")],
                         [warning("Stopped early", .error), warning("Hasn't run for 3 days")]] {
            ViewHost.render(SlotWarningLink(warnings: warnings, onOpenHealth: {}), size: CGSize(width: 520, height: 40))
        }
    }
}

@Suite("Schedules — rows fit the width they get")
struct SchedulesRowLayoutTests {
    @Test("a wide list shows what each run does; a narrow one drops that before anything else")
    func descriptionNeedsRoom() {
        let floor = SchedulesRowLayout.minWidthWithDescription(scale: 1)
        #expect(SchedulesRowLayout(available: floor).showsDescription)
        #expect(!SchedulesRowLayout(available: floor - 1).showsDescription)
        #expect(SchedulesRowLayout(available: 1600).showsDescription)
        #expect(!SchedulesRowLayout(available: 480).showsDescription)
    }

    @Test("the fixed columns never ask for more than the list has, with or without the description")
    func columnsFit() {
        // The narrowest the list gets: the smallest window, less the sidebar and an open detail pane.
        let narrowest = MainWindowSize.minWidth - LayoutSize.sidebarWidth - DetailPaneLayout.compactWidth
        for size in TextScale.Size.allCases {
            let scale = size.factor
            let floor = SchedulesRowLayout.minWidthWithDescription(scale: scale)
            let wide = SchedulesRowLayout(scale: scale, available: floor)
            let fixed = wide.time + wide.name + wide.description + wide.note + SchedulesRowLayout.marker
                + SchedulesRowLayout.spacing * 4 + SchedulesRowLayout.hPadding * 2
            #expect(fixed <= floor + 4, "\(size): \(fixed) > \(floor)")
            // Narrow: beside the time and the note there is still room for a name.
            let narrow = SchedulesRowLayout(scale: scale, available: narrowest)
            #expect(!narrow.showsDescription)
            let taken = narrow.time + narrow.note + SchedulesRowLayout.marker + SchedulesRowLayout.spacing * 3
                + SchedulesRowLayout.hPadding * 2
            #expect(narrowest - taken >= 110, "\(size): \(narrowest - taken) pt left for the name")
        }
    }

    @Test("larger text widens the time and note columns, and needs more room for the description")
    func scalesWithTextSize() {
        let standard = SchedulesRowLayout(scale: 1, available: 2000)
        let largest = SchedulesRowLayout(scale: TextScale.Size.largest.factor, available: 2000)
        #expect(largest.time > standard.time)
        #expect(largest.note > standard.note)
        #expect(SchedulesRowLayout.minWidthWithDescription(scale: TextScale.Size.largest.factor)
                > SchedulesRowLayout.minWidthWithDescription(scale: 1))
        // A scale under 1 is treated as 1.
        #expect(SchedulesRowLayout(scale: 0.5, available: 2000).time == standard.time)
        // A line under a row starts where the row's name does.
        #expect(standard.textLeading
                == SchedulesRowLayout.hPadding + SchedulesRowLayout.marker + SchedulesRowLayout.spacing * 2 + standard.time)
    }
}

@Suite("View smoke — Schedules page parts", .serialized)
@MainActor
struct SchedulesPartsSmokeTests {
    @Test("the header renders with a sentence and with none yet")
    func headerRenders() {
        for subtitle in ["Next: Morning briefing at 08:00, in 20 minutes.", nil] {
            ViewHost.render(SchedulesHeader(subtitle: subtitle, onAddSlot: {}, canAddSlot: subtitle != nil),
                            size: CGSize(width: 700, height: 90))
        }
    }

    @Test("the list renders held by a usage limit, before that is known, and with every kind of group")
    func listRenders() {
        var selected: String? = "morning-briefing"
        let binding = Binding(get: { selected }, set: { selected = $0 })
        let slots = [slot("morning-briefing", at: "08:00", type: .briefing), slot("midday-review", at: "11:00"),
                     slot("weekend-briefing", at: "08:30", days: ["Sat", "Sun"], type: .briefing),
                     slot("no-days", at: "07:00", days: []), slot("broken", at: "soon")]
        for hold in [SchedulesAgenda.Hold.none, .unknown, .held(until: now.addingTimeInterval(3600)), .held(until: nil)] {
            ViewHost.render(
                SchedulesList(agenda: SchedulesAgenda.compose(slots: slots, now: now, calendar: utc, hold: hold),
                              newDraftSlot: SchedulesView.makeNewDraftSlot(key: "new-slot-1"),
                              selectedSlotKey: binding, unsavedKeys: ["midday-review"], now: now, hold: hold),
                size: CGSize(width: 760, height: 520))
        }
    }

    @Test("the detail pane renders a saved schedule and a new one")
    func detailPaneRenders() {
        for isNew in [false, true] {
            ViewHost.render(
                SchedulesDetailPane(slot: slot("morning-briefing", at: "08:00", type: .briefing), isNewDraft: isNew,
                                    onSave: { _, _ in }, onDelete: {}, onRevertNewDraft: isNew ? {} : nil,
                                    defaultModel: "opus"),
                size: CGSize(width: 380, height: 800))
        }
    }

    @Test("the one-off run bar renders idle, starting, started, failed and blocked")
    func oneOffRunBarRenders() {
        let phases: [OneOffRuns.Phase] = [.idle, .starting(.briefing), .started(.research),
                                          .failed(.dreaming, details: "failed: lock_held")]
        for phase in phases {
            for blocked in [nil, "Morning briefing is running. Scout runs one at a time."] {
                ViewHost.render(OneOffRunBar(phase: phase, blockedReason: blocked, onStart: { _ in }),
                                size: CGSize(width: 760, height: 80))
            }
        }
    }
}
