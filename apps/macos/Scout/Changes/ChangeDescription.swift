import Foundation

/// What a change is, in words that need no knowledge of Scout: who made it and to what, where its trial stands,
/// what it touched, and what the owner can do about it. Pure, and built only from the fields the change row
/// already carries (plus the exact edit, once the owner has asked for it).
nonisolated enum ChangeDescription {

    // MARK: - Who made it, and to what

    /// An update of Scout itself, installed rather than written by a run or by the owner.
    static func isUpdate(_ row: ChangeRow) -> Bool { row.kind == "upgrade" || row.authorLane == "update" }

    /// Made in one of the owner's own sessions, not by a scheduled run.
    static func isOwners(_ row: ChangeRow) -> Bool { row.authorLane == "interactive" }

    /// One sentence saying what kind of change this is.
    static func kindLine(_ row: ChangeRow) -> String {
        if isUpdate(row) { return "An update of Scout itself." }
        let mine = isOwners(row)
        let what: String
        switch row.kind {
        case "rollback":
            what = mine ? "You took back an earlier change" : "Scout took back an earlier change"
        case "brain-edit":
            what = mine ? "A change you made to Scout's instructions" : "A change Scout made to its own instructions"
        case "driver":
            what = mine ? "A change you made to the scripts that run Scout" : "A change Scout made to the scripts that run it"
        case "kb-structure":
            what = mine ? "You moved or renamed notes in the knowledge base" : "Scout moved or renamed notes in the knowledge base"
        case "wishlist-done":
            what = mine ? "You finished an item on Scout's wish list" : "Scout finished an item on its wish list"
        default:
            what = mine ? "A change you made to how Scout works" : "A change Scout made to how it works"
        }
        return what + when(row) + "."
    }

    /// ", during a dreaming run": the kind of run that made it, when the row says.
    private static func when(_ row: ChangeRow) -> String {
        switch row.authorLane {
        case "interactive": return ", in one of your own sessions"
        case "briefing": return ", during a briefing"
        case "consolidation": return ", during a consolidation"
        case "dreaming": return ", during a dreaming run"
        case "research": return ", during a research run"
        case "work": return ", during a work session"
        default: return ""
        }
    }

    /// Said for a change to what Scout may do on its own that went through "Needs your OK"; nil for any other,
    /// and for one flagged as made without asking (`flagLine` speaks for that).
    static func approvedLine(_ row: ChangeRow) -> String? {
        guard row.governance, row.governanceBypass.isEmpty else { return nil }
        return "It changes what Scout may do on its own. Changes like this wait for your OK, and can't be undone from here."
    }

    /// Said for a change the engine flagged as changing a rule without asking; nil for any other. It reports,
    /// and asks nothing.
    static func flagLine(_ row: ChangeRow) -> String? {
        guard !row.governanceBypass.isEmpty else { return nil }
        var seen = Set<String>()
        let words = row.governanceBypass.map(GovernanceBypass.words(for:)).filter { seen.insert($0).inserted }
        return "It changed \(list(words)) without asking."
    }

    /// The sentences under the detail's title, in order: what kind of change it is, whether it needed the owner's
    /// OK or skipped it, where its undo stands, and where its trial stands. `pending` is an Undo the owner asked
    /// for that no refreshed row shows yet.
    static func aboutLines(_ row: ChangeRow, in changes: [ChangeRow], pending: Bool, now: Date,
                           calendar: Calendar = .current) -> [String] {
        let lines = [
            kindLine(row), approvedLine(row), flagLine(row),
            DetailModel.rollbackStatus(row, in: changes, pending: pending),
            trialLine(row, now: now, calendar: calendar),
        ]
        return lines.compactMap { $0 }
    }

    // MARK: - Its trial

    /// Where the change's trial stands, or why it has none. Nil when the undo line already says everything
    /// (a change that was taken back, or one that takes another back).
    static func trialLine(_ row: ChangeRow, now: Date, calendar: Calendar = .current) -> String? {
        let test = row.test
        if test.rolledBackBy != nil { return nil }
        let day = test.reviewOn.flatMap { reviewDay($0, calendar: calendar) }
            .map { FlaggedEdits.day($0, now: now, calendar: calendar) }
        switch test.state {
        case "testing":
            return day.map { "On trial until \($0)." } ?? "On trial."
        case "done":
            let ended = day.map { "Its trial ended on \($0)" } ?? "Its trial has ended"
            switch test.verdict {
            case "helped": return "\(ended): it looks like it helped."
            case "hurt": return "\(ended): it looks like it made things worse."
            case "no clear effect": return "\(ended), with no clear effect either way."
            case "can't tell": return "\(ended), and Scout can't tell whether it helped."
            default: return "\(ended)."
            }
        default:
            if row.kind == "rollback" { return nil }
            if isUpdate(row) { return "Updates aren't put on trial, and can't be undone from here." }
            if isOwners(row) { return "Your own changes aren't put on trial, and Scout doesn't undo them." }
            if row.backfilled { return "This change is from before Scout began running trials, so it can't be undone from here." }
            return "This change wasn't put on trial, so it can't be undone from here."
        }
    }

    /// `YYYY-MM-DD` as a day in the reader's calendar.
    private static func reviewDay(_ raw: String, calendar: Calendar) -> Date? {
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "en_US_POSIX")
        formatter.calendar = calendar
        formatter.timeZone = calendar.timeZone
        formatter.dateFormat = "yyyy-MM-dd"
        formatter.isLenient = false
        return formatter.date(from: raw)
    }

    // MARK: - What the owner can do

    /// Undo is offered only for a change Scout could take back: one that was put on trial, did not go through
    /// "Needs your OK", and has not been taken back already. Whether it can run right now is
    /// `ChangeActions.canUndo`.
    static func offersUndo(_ row: ChangeRow) -> Bool { ChangeActions.canUndo(row, verified: true) }

    /// Why an offered Undo is off, when nothing else on the sheet says why.
    static func undoNote(_ row: ChangeRow, verified: Bool) -> String? {
        offersUndo(row) && !verified ? "Undo is off until Scout can check this history against git." : nil
    }

    /// True when the trial reached a judgement the owner can disagree with. "Undone" is a fact, not a judgement,
    /// and a verdict already marked wrong has been answered.
    static func canDispute(_ row: ChangeRow) -> Bool {
        ChangeActions.canMarkWrong(row) && row.test.rolledBackBy == nil && row.test.verdict != "rolled back"
    }

    static func markedWrongLine(_ row: ChangeRow) -> String? {
        row.test.markedWrong ? "You marked this verdict as wrong." : nil
    }

    /// The small lines at the foot of the detail: that the verdict was marked wrong, why Undo is off, and what the
    /// last press did (`message`). Nothing is said twice: a line already in `saidAbove` is left out, and so is the
    /// "noted" message once the row itself shows the mark.
    static func notes(_ row: ChangeRow, verified: Bool, message: String?, saidAbove: [String]) -> [String] {
        let marked = markedWrongLine(row)
        let said = marked != nil && message == DetailModel.wrongRecordedMessage ? nil : message
        var out: [String] = []
        for line in [marked, undoNote(row, verified: verified), said] {
            guard let line, !line.isEmpty, !saidAbove.contains(line), !out.contains(line) else { continue }
            out.append(line)
        }
        return out
    }

    // MARK: - What it touched

    /// "Changed 3 files: the dreaming instructions, 2 scripts and the note “a”." Once the exact edit has been
    /// read, the lines it added and removed follow. Nil when neither the row nor the edit names a file.
    static func changedLine(_ row: ChangeRow, edit: EditSummary? = nil) -> String? {
        let listed = unique(row.files)
        let edited = unique(edit?.files.map(\.path) ?? [])
        let paths = listed.isEmpty ? edited : listed
        guard !paths.isEmpty else { return nil }
        let count = "\(paths.count) \(paths.count == 1 ? "file" : "files")"
        var sentence = filesPhrase(paths).map { "Changed \(count): \($0)." } ?? "Changed \(count)."
        guard let edit, !edit.files.isEmpty else { return sentence }
        let counts = EditSummary.lineCounts(added: edit.added, removed: edit.removed)
        if Set(edited) == Set(paths) {
            sentence += " \(counts)"
        } else {
            // The engine prints the exact edit only for the files that change how Scout works.
            let part = filesPhrase(edited).map { " (\($0))" } ?? ""
            sentence += " Scout keeps the exact lines for part of it\(part). \(counts)"
        }
        if edit.cut { sentence += " The edit is too long to read in full, so this counts only its first part." }
        return sentence
    }

    /// The files in plain words, grouped by what they are: "the main instructions, 2 scripts and 3 notes".
    /// Nil when there are none, or when none of them is something the reader has a name for.
    static func filesPhrase(_ files: [String]) -> String? {
        let paths = unique(files)
        var phrases: [String] = []
        var scripts: [String] = [], wishes: [String] = [], notes: [String] = [], records: [String] = []
        var settings = false, actionItems = false, other = 0
        var instructions = Set<String>()
        for path in paths {
            // Layout v2 paths (scout/brain, scout/scripts, scout/records/wishlist) and, for older commits, v1.
            if let file = instructionFile(path) { instructions.insert(file) }
            else if path == "scout-config.yaml" { settings = true }
            else if path.hasPrefix(VaultLayout.V1.scriptsDir + "/") || path.hasPrefix(VaultLayout.scriptsDir + "/") { scripts.append(path) }
            else if path.hasPrefix(VaultLayout.V1.wishlistDir + "/") || path.hasPrefix(VaultLayout.wishlistDir + "/") { wishes.append(path) }
            // After the wishlist, which is inside the records folder: the session log, mistake audit, connector health.
            else if path.hasPrefix(VaultLayout.recordsDir + "/") { records.append(path) }
            else if path.hasPrefix(VaultLayout.knowledgeBase + "/") || path.hasPrefix("knowledge_base/") { notes.append(path) }
            else if path.hasPrefix(VaultLayout.actionItemsDir + "/") { actionItems = true }
            else { other += 1 }
        }
        for file in instructionOrder where instructions.contains(file) { phrases.append(instructionNames[file] ?? "") }
        if settings { phrases.append("Scout's settings") }
        if let phrase = group(scripts, one: "the script", many: "scripts", name: readableName) { phrases.append(phrase) }
        if let phrase = group(wishes, one: "the wish-list item", many: "wish-list items", name: readableName) { phrases.append(phrase) }
        if let phrase = group(notes, one: "the note", many: "notes", name: KBNode.displayName(forPath:)) { phrases.append(phrase) }
        if !records.isEmpty { phrases.append("Scout's own records") }
        if actionItems { phrases.append("the action items") }
        guard !phrases.isEmpty else { return nil }
        if other > 0 { phrases.append("\(other) other \(other == 1 ? "file" : "files")") }
        return list(phrases)
    }

    private static let instructionOrder = ["SKILL.md", "DREAMING.md", "RESEARCH.md", "RESPOND.md"]
    private static let instructionNames: [String: String] = [
        "SKILL.md": "the main instructions",
        "DREAMING.md": "the dreaming instructions",
        "RESEARCH.md": "the research instructions",
        "RESPOND.md": "the instructions for replying to messages",
    ]

    /// The brain skill a path names (`SKILL.md` at the vault root on layout v1, under `scout/brain/` on v2), or nil.
    private static func instructionFile(_ path: String) -> String? {
        let prefix = VaultLayout.brainDir + "/"
        let file = path.hasPrefix(prefix) ? String(path.dropFirst(prefix.count)) : path
        return instructionNames[file] != nil ? file : nil
    }

    /// One file is named; several are counted.
    private static func group(_ paths: [String], one: String, many: String, name: (String) -> String) -> String? {
        switch paths.count {
        case 0: return nil
        case 1: return "\(one) \u{201C}\(name(paths[0]))\u{201D}"
        default: return "\(paths.count) \(many)"
        }
    }

    /// A file's own name without its folder or extension, as words: `check-clock.py` reads "Check clock".
    private static func readableName(_ path: String) -> String {
        DisplayName.humanize(KBNode.displayName(forPath: path))
    }

    // MARK: - Whether there is more to show than the row

    /// True when the detail has something the change's row in the list does not: files it touched, a trial,
    /// an undo, a flag, an approval, or a note to open. A change with none of these opens nothing.
    static func hasMoreThanItsRow(_ row: ChangeRow) -> Bool {
        !row.files.isEmpty || row.test.state != "not-tested" || row.test.rolledBackBy != nil || row.reverts != nil
            || row.governance || !row.governanceBypass.isEmpty || row.why.type == "pattern" || row.why.type == "wishlist"
    }

    /// "Technical details" is offered when the change lists files, or once its edit has been asked for.
    static func offersEdit(_ row: ChangeRow, asked: Bool) -> Bool { !row.files.isEmpty || asked }

    /// True when `id` is a change in `rows` whose detail has more to show than its row.
    static func opens(_ id: String, in rows: [ChangeRow]) -> Bool {
        rows.first { $0.id == id }.map(hasMoreThanItsRow) ?? false
    }

    // MARK: - Lists

    /// "a", "a and b", "a, b and c".
    static func list(_ words: [String]) -> String {
        switch words.count {
        case 0: return ""
        case 1: return words[0]
        default: return "\(words.dropLast().joined(separator: ", ")) and \(words[words.count - 1])"
        }
    }

    private static func unique(_ items: [String]) -> [String] {
        var seen = Set<String>()
        return items.filter { !$0.isEmpty && seen.insert($0).inserted }
    }
}
