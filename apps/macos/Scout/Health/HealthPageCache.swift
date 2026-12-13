import Foundation

/// Everything the Health page draws from its two reads: the verdict and cards, and the run history.
nonisolated struct HealthPageData: Equatable, Sendable {
    let panel: HealthPanelModel
    let history: RunHistory
}

/// Builds `HealthPageData` once per change of what it is made from, not once per render.
///
/// The page used to rebuild its whole model on every render, mapping every run through the
/// naming tables each time. The view keeps one cache for its lifetime and asks it on each
/// render; comparing the inputs is cheap next to building. The inputs include when the run
/// history was last read (so a re-read refreshes the times the page says, "today at …"), the
/// day, and the Mac's zone, so midnight or a change of zone regroups the days.
final class HealthPageCache {
    nonisolated struct Inputs: Equatable, Sendable {
        let ledger: RunLedger?
        let doctor: DoctorReport?
        let doctorError: String?
        let checked: Date?
        let day: Date
        let timeZone: TimeZone
    }

    /// How many times the cache built the page: a test hook.
    private(set) var builds = 0
    private var last: (inputs: Inputs, data: HealthPageData)?

    func data(ledger: RunLedger?, doctor: DoctorReport?, doctorError: String?, checked: Date?,
              now: Date = Date(), calendar: Calendar = .current, locale: Locale = .current) -> HealthPageData {
        let inputs = Inputs(ledger: ledger, doctor: doctor, doctorError: doctorError, checked: checked,
                            day: calendar.startOfDay(for: now), timeZone: calendar.timeZone)
        if let last, last.inputs == inputs { return last.data }
        let data = Self.build(ledger: ledger, doctor: doctor, doctorError: doctorError, now: now,
                              calendar: calendar, locale: locale)
        builds += 1
        last = (inputs, data)
        return data
    }

    static func build(ledger: RunLedger?, doctor: DoctorReport?, doctorError: String?, now: Date,
                      calendar: Calendar = .current, locale: Locale = .current) -> HealthPageData {
        let panel = HealthPanelModel(ledger: ledger, doctor: doctor, doctorError: doctorError, now: now)
        let history = RunHistory.build(runs: ledger?.runs ?? [], since: ledger?.since,
                                       truncated: ledger?.truncated ?? false, now: now,
                                       calendar: calendar, locale: locale)
        return HealthPageData(panel: panel, history: history)
    }
}
