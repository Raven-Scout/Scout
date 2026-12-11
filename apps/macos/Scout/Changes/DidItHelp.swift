import Foundation

/// The counts behind "Did it help?": how the finished trials came out, how many changes share a trial, and whether
/// the mistakes the changes were aimed at came back. Read from the change rows already in the snapshot.
nonisolated struct TrialCounts: Equatable, Sendable {
    var finished = 0
    var helped = 0
    var harmful = 0
    var noClearDifference = 0
    /// Finished, but the test couldn't judge it (the owner was away, or too little to go on).
    var cantTell = 0
    /// Finished by being taken back before the trial could judge it.
    var takenBack = 0
    var onTrial = 0
    /// How many changes typically share one trial window, this change included; 0 when none overlap.
    var typicalShared = 0
    /// Finished changes aimed at a recorded mistake that has an "after" count.
    var aimed = 0
    /// Of those, how many saw their mistake recorded again after the change, and before it.
    var cameBack = 0
    var seenBefore = 0

    init(finished: Int = 0, helped: Int = 0, harmful: Int = 0, noClearDifference: Int = 0, cantTell: Int = 0,
         takenBack: Int = 0, onTrial: Int = 0, typicalShared: Int = 0, aimed: Int = 0, cameBack: Int = 0,
         seenBefore: Int = 0) {
        self.finished = finished; self.helped = helped; self.harmful = harmful
        self.noClearDifference = noClearDifference; self.cantTell = cantTell; self.takenBack = takenBack
        self.onTrial = onTrial
        self.typicalShared = typicalShared; self.aimed = aimed; self.cameBack = cameBack; self.seenBefore = seenBefore
    }

    init(_ rows: [ChangeRow]) {
        var overlaps: [Int] = []
        for row in rows {
            let test = row.test
            if test.state == "testing" { onTrial += 1 }
            if test.state == "testing" || test.state == "done", !test.overlap.isEmpty { overlaps.append(test.overlap.count + 1) }
            guard test.state == "done" else { continue }
            finished += 1
            // By what the trial found; a change taken back keeps its finding ("helped" stays helped).
            if test.verdict == "hurt" || (test.suspect && test.rolledBackBy == nil) {
                harmful += 1
            } else {
                switch test.verdict {
                case "helped": helped += 1
                case "no clear effect": noClearDifference += 1
                case "rolled back": takenBack += 1
                default: cantTell += 1
                }
            }
            if let before = test.baseline, let after = test.after, !before.recurrences.isEmpty {
                aimed += 1
                if after.recurrences.values.reduce(0, +) > 0 { cameBack += 1 }
                if before.recurrences.values.reduce(0, +) > 0 { seenBefore += 1 }
            }
        }
        // The middle value: one busy week shouldn't speak for every trial.
        let sorted = overlaps.sorted()
        typicalShared = sorted.isEmpty ? 0 : sorted[sorted.count / 2]
    }
}

/// "Did it help?" as one honest paragraph, generated from `TrialCounts`. It leads with the caveat that decides how
/// much the rest means: when many changes share a trial, no result belongs to one of them. Pure.
nonisolated enum DidItHelp {
    static let heading = "Did it help?"

    /// Nil until the snapshot is read: a page that hasn't read the trials says nothing about them.
    static func paragraph(_ snapshot: ChangesSnapshot?) -> String? {
        snapshot.map { paragraph(TrialCounts($0.changes.changes)) }
    }

    static func paragraph(_ counts: TrialCounts) -> String {
        var sentences: [String] = []
        if counts.typicalShared > 1 {
            sentences.append("Scout can't tell yet, change by change: about \(counts.typicalShared) changes land in each two-week trial, so they share one result.")
        }
        sentences.append(outcome(counts))
        if let mistakes = mistakes(counts) { sentences.append(mistakes) }
        return sentences.joined(separator: " ")
    }

    static func outcome(_ c: TrialCounts) -> String {
        let trial = c.onTrial == 1 ? "1 change is on trial now" : "\(c.onTrial) changes are on trial now"
        switch c.finished {
        case 0:
            return c.onTrial == 0
                ? "No change has been through a trial yet, so there is nothing to tell."
                : "No trial has finished yet; \(trial)."
        case 1:
            let how: String
            if c.helped == 1 { how = "it looks like it helped" }
            else if c.harmful == 1 { how = "it looks like it made things worse" }
            else if c.noClearDifference == 1 { how = "it shows no clear difference" }
            else if c.cantTell == 1 { how = "Scout couldn't judge it" }
            else { how = "the change was taken back" }
            return "One trial has finished so far: \(how)."
        default:
            var parts: [String] = []
            if c.noClearDifference > 0 { parts.append("\(c.noClearDifference) show no clear difference") }
            if c.helped > 0 { parts.append(c.helped == 1 ? "1 looks like it helped" : "\(c.helped) look like they helped") }
            if c.harmful > 0 {
                parts.append(c.harmful == 1 ? "1 looks like it made things worse" : "\(c.harmful) look like they made things worse")
            }
            if c.cantTell > 0 { parts.append(c.cantTell == 1 ? "1 couldn't be judged" : "\(c.cantTell) couldn't be judged") }
            if c.takenBack > 0 { parts.append(c.takenBack == 1 ? "1 was taken back" : "\(c.takenBack) were taken back") }
            let tail = parts.isEmpty ? "" : ", \(ChangeDescription.list(parts))"
            return "Of the \(c.finished) trials finished so far\(tail)."
        }
    }

    /// Whether the mistakes the finished changes were aimed at came back; nil when none was aimed at one.
    static func mistakes(_ c: TrialCounts) -> String? {
        guard c.aimed > 0 else { return nil }
        if c.aimed == 1 {
            if c.cameBack > 0 { return "The mistake the one finished change was aimed at has been recorded again." }
            return c.seenBefore == 0
                ? "The mistake the one finished change was aimed at hasn't been recorded again, but it wasn't recorded in the two weeks before either."
                : "The mistake the one finished change was aimed at hasn't been recorded again since."
        }
        if c.cameBack > 0 {
            return c.cameBack == 1
                ? "1 of the \(c.aimed) mistakes these changes were aimed at has been recorded again."
                : "\(c.cameBack) of the \(c.aimed) mistakes these changes were aimed at have been recorded again."
        }
        let none = "None of the \(c.aimed) mistakes these changes were aimed at has been recorded again"
        return c.seenBefore == 0 ? "\(none), but none was recorded in the two weeks before either." : "\(none) since."
    }
}
