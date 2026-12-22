import Foundation

/// The order the Schedules page lists schedules in, whichever view is chosen:
/// by time of day, earliest first. Two schedules at the same time go by the
/// name the page shows, so the order never depends on how the engine happened
/// to list them.
nonisolated enum SchedulesOrder {
    static func byTimeOfDay(_ slots: [Slot]) -> [Slot] {
        slots.sorted { a, b in
            let (aMinute, bMinute) = (minuteOfDay(a.firesAtLocal), minuteOfDay(b.firesAtLocal))
            if aMinute != bMinute { return aMinute < bMinute }
            let byName = DisplayName.slotKey(a.key).localizedStandardCompare(DisplayName.slotKey(b.key))
            if byName != .orderedSame { return byName == .orderedAscending }
            return a.key < b.key
        }
    }

    /// Minutes past midnight for a schedule's "HH:MM" time. A time that
    /// doesn't read as one sorts last rather than passing for midnight.
    static func minuteOfDay(_ time: String) -> Int {
        let parts = time.split(separator: ":", omittingEmptySubsequences: false)
        guard parts.count == 2, let hour = Int(parts[0]), let minute = Int(parts[1]),
              (0..<24).contains(hour), (0..<60).contains(minute) else { return Int.max }
        return hour * 60 + minute
    }
}
