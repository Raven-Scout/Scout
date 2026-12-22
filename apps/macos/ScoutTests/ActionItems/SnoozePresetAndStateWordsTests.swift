import Testing
import Foundation
import SwiftUI
@testable import Scout

/// Snooze presets count from the real today, whatever day is on screen.
@Suite("Action Items — snooze presets")
struct SnoozePresetTests {
    private let calendar = Calendar.current

    private func day(_ y: Int, _ m: Int, _ d: Int, hour: Int = 12) -> Date {
        calendar.date(from: DateComponents(year: y, month: m, day: d, hour: hour))!
    }

    @Test("snooze presets count from the real today on an old file")
    func snoozeFromOldFile() throws {
        let old = day(2026, 7, 20, hour: 0)
        let now = day(2026, 11, 19, hour: 15)
        #expect(SnoozeDates.anchor(sourceDate: old, now: now, calendar: calendar) == calendar.startOfDay(for: now))
        let tomorrow = try #require(SnoozeDates.target(days: 1, sourceDate: old, now: now, calendar: calendar))
        #expect(calendar.isDate(tomorrow, inSameDayAs: day(2026, 11, 20)))
        #expect(tomorrow > now)
    }

    @Test("snooze presets on today's file are unchanged")
    func snoozeFromToday() throws {
        let todayFile = day(2026, 11, 19, hour: 0)
        let now = day(2026, 11, 19, hour: 9)
        let week = try #require(SnoozeDates.target(days: 7, sourceDate: todayFile, now: now, calendar: calendar))
        #expect(calendar.isDate(week, inSameDayAs: day(2026, 11, 26)))
    }

    /// The card's right-click Snooze menu goes through `presetTarget`, so it
    /// must follow the popover's rule, not count from the day on screen.
    @MainActor
    @Test("the right-click Snooze presets count from the real today too")
    func contextMenuSnoozePresets() throws {
        let old = day(2026, 7, 20, hour: 0)
        let now = day(2026, 11, 19, hour: 15)
        for preset in SnoozePopoverView.presets {
            let target = try #require(SnoozePopoverView.presetTarget(days: preset.days, from: old, now: now))
            #expect(target == SnoozeDates.target(days: preset.days, sourceDate: old, now: now, calendar: calendar),
                    "\(preset.label)")
            #expect(target > now, "\(preset.label) on an old file landed in the past")
        }
        let tomorrow = try #require(SnoozePopoverView.presetTarget(days: 1, from: old, now: now))
        #expect(calendar.isDate(tomorrow, inSameDayAs: day(2026, 11, 20)))
    }
}

/// The action-item states are explained, and one menu item says "Launch
/// Claude Code".
@Suite("Action Items — states explained, one Launch Claude Code")
@MainActor
struct ActionItemStatesExplainedTests {
    private func section(_ heading: String) throws -> ActionSection {
        let text = ["# Action Items — 2026-07-20", "", heading, "- [ ] [#AAAA] **A task**"].joined(separator: "\n")
        let url = URL(fileURLWithPath: "/tmp/action-items-2026-07-20.md")
        return try #require(ActionItemsParser.parse(text: text, sourceURL: url, sourceBytes: text.utf8.count).sections.first)
    }

    @Test("Parked and Recently Completed headers carry their glossary entry")
    func headersExplainTheirState() throws {
        #expect(SectionView.glossaryTerm(for: try section("## 🅿️ Parked")) == .parked)
        #expect(SectionView.glossaryTerm(for: try section("## ✅ Recently Completed")) == .done)
        #expect(SectionView.glossaryTerm(for: try section("## 🔴 Urgent")) == nil)
    }

    @Test("On hold and Done explain themselves, not just repeat the word")
    func statesExplain() {
        #expect(BoardState.hold.help == GlossaryTerm.onHold.definition)
        #expect(BoardState.done.help == GlossaryTerm.done.definition)
        #expect(BoardState.hold.help != BoardState.hold.label)
    }

    @Test("only the split button says Launch Claude Code; the terminal item names the terminal")
    func oneLaunchClaudeCode() {
        for terminal in CLITerminal.allCases {
            let label = LaunchClaudeMenu.cliMenuLabel(for: terminal)
            #expect(!label.hasPrefix("Launch Claude Code"), "\(terminal): \(label)")
            #expect(label.contains("Claude Code"))
        }
    }

    @Test("the launch menu renders")
    func launchMenuRenders() {
        ViewHost.render(
            LaunchClaudeMenu(
                task: SmokeFixtures.task(),
                scoutDirectory: URL(fileURLWithPath: "/tmp/scout"),
                launchError: .constant(nil)),
            size: CGSize(width: 400, height: 60))
    }

    /// A day with no file is not an empty list, and must not read like one.
    @Test("a day with no list says so plainly, never that there is nothing to do")
    func aMissingDaySaysThereIsNoList() {
        let texts = [
            ActionItemsView.missingDayText(day: "Jul 20", isFuture: false, isToday: true),
            ActionItemsView.missingDayText(day: "Jul 20", isFuture: false, isToday: false),
            ActionItemsView.missingDayText(day: "Jul 20", isFuture: true, isToday: false),
        ]
        #expect(Set(texts).count == 3)
        for text in texts {
            #expect(text.contains("list"))
            #expect(!text.lowercased().contains("nothing"))
            #expect(!text.lowercased().contains("no action items"))
        }
        #expect(texts[1].contains("Jul 20"))
    }
}
