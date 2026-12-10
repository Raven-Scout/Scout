import Foundation

/// A dated meeting file (`knowledge-base/<space>/meetings/<slug>/YYYY-MM-DD.md`) read into the parts the meeting
/// page shows, and the line-exact edits it writes back. The template is the meeting-prep phase's
/// (`plugin/phases/core/meeting-prep.md`): a title, Time and Attendees, `## Prep` with `###` parts, `## Notes`
/// and `## Synthesis`, separated by `***` rules.
///
/// Editing goes through an edit session, one per edit: `PartEdit` for a Prep part, `NotesEdit` for the Notes
/// box. A session locates its lines once, when it opens, and every write moves them with what it wrote; it never
/// re-locates them by parsing, so a line typed into it (a rule, a heading, a comment, a code fence) cannot move
/// its bounds. A write that returns nil means the file no longer holds what the session wrote there: stop
/// writing and reload. When the edit ends, read the file again with `init(text:)`.
nonisolated struct MeetingFile: Equatable, Sendable {
    /// A `###` subsection of `## Prep` (or, in a file without `## Prep`, a headed part of the body before Notes
    /// and Synthesis): the prototype's "section" (`docSections`). `others` uses the same shape.
    struct PrepPart: Equatable, Sendable {
        /// The heading's text without its `#`s; nil for lines before the first heading or after a rule.
        let heading: String?
        /// The part's body lines (0-based, end exclusive), blank lines at either end left out. A part with no text
        /// has an empty range at the line after its heading.
        let lines: Range<Int>
        /// Those lines joined with "\n", comment lines included (a part's editor shows them).
        let body: String
    }

    /// The first `# ` heading before any `## ` section, without a trailing " \u{2014} YYYY-MM-DD" (or
    /// " - YYYY-MM-DD"); nil when there is none or it is empty.
    let title: String?
    /// `**Time:**` and `**Attendees:**` values, trimmed; nil when absent or empty.
    let time: String?
    let attendees: String?
    /// Whether the file has a `## Prep` heading.
    let hasPrep: Bool
    let prep: [PrepPart]
    /// What the file holds that is none of the above, in file order, for the page to show read only: a `#` or
    /// `##` section the template does not know (`## Agenda` after Synthesis, or a `## ` typed into a Prep part,
    /// which splits it on the next read), and text between the title and `## Prep` (heading nil). A rule that is
    /// a section's last line is the separator before the next one and is left out, as for Notes.
    let others: [PrepPart]
    /// The `## Notes` body as the Notes box shows it: without the placeholder (the HTML comment lines directly
    /// under the heading) and without the separator rule before `## Synthesis`, blank lines at either end left
    /// out; "" when there is no Notes heading or nothing under it. A comment typed among the notes is shown.
    let notes: String
    /// Non-blank lines of `notes` (a row's "2 notes").
    let noteCount: Int
    /// The lines a Notes write replaces (the notes and the blank lines around them); nil without `## Notes`.
    let notesLines: Range<Int>?
    /// The `## Synthesis` body without its placeholder (the HTML comment lines directly under the heading, as
    /// for Notes) and without a separator rule before a following section, trimmed; "" when not written.
    let synthesis: String

    /// Frontmatter (a leading `---` block) is skipped for parsing, never removed. Lines split on "\n"; a "\r" at a
    /// line's end is ignored when matching and kept when writing. Headings may be indented up to three spaces and
    /// may close with `#`s.
    ///
    /// Where things end: a Prep part at the next `#`, `##` or `###` heading or a thematic break (`***`, `---`,
    /// `___`); `####` and deeper stay inside it. Notes runs from its heading to `## Synthesis` or the end of the
    /// file, nothing else ends it; a rule that is the last non-blank line before `## Synthesis` is the template's
    /// separator, not a note (so a rule typed as the very last line of Notes reads as that separator). Synthesis
    /// and the `others` sections run to the next `#` or `##` heading. Inside a fenced code block that closes
    /// (before `## Prep`, `## Notes` or `## Synthesis`) nothing is a heading or a rule; a fence that does not close
    /// by then is plain text.
    init(text: String) {
        let scan = Scan(text)
        title = scan.titleIndex.flatMap { scan.headingText($0) }.map(Self.withoutDate).flatMap { $0.isEmpty ? nil : $0 }
        time = scan.header.time
        attendees = scan.header.attendees
        hasPrep = scan.prepIndex != nil

        var prep: [PrepPart] = []
        var others: [PrepPart] = []
        let introStart = scan.header.contentStart
        if let prepIndex = scan.prepIndex {
            if let intro = scan.part(heading: nil, lines: introStart..<scan.firstSection, keepEmpty: false) {
                others.append(intro)
            }
            prep = scan.parts(in: scan.partsRegion, from: prepIndex + 1) { scan.level($0) == 3 }
        } else {
            let region = scan.partsRegion
            prep = scan.parts(in: region, from: min(max(introStart, region.lowerBound), region.upperBound)) {
                $0 != scan.titleIndex && (scan.level($0).map { $0 <= 3 } ?? false)
            }
        }
        for start in scan.sectionStarts where start != scan.prepIndex && start != scan.notesIndex
            && start != scan.synthesisIndex && (scan.prepIndex != nil || start >= scan.partsRegion.upperBound) {
            // A rule that is the section's last line separates it from the next one, as in the template.
            let end = scan.separator(before: scan.sectionEnd(start), from: start + 1) ?? scan.sectionEnd(start)
            if let other = scan.part(heading: scan.headingText(start), lines: (start + 1)..<end, keepEmpty: true) {
                others.append(other)
            }
        }
        self.prep = prep
        self.others = others.sorted { $0.lines.lowerBound < $1.lines.lowerBound }

        notesLines = scan.notesRegion
        let shown = scan.notesRegion.map { scan.plain[scan.trimmed($0)] } ?? []
        notes = shown.joined(separator: "\n")
        noteCount = shown.filter { !$0.allSatisfy(\.isWhitespace) }.count
        synthesis = scan.synthesisContent.map { scan.plain[$0].joined(separator: "\n") } ?? ""
    }

    // MARK: - Line roles

    /// What a line is to the page: shown by a part, a section, Notes or Synthesis, or structure the page draws
    /// itself (the title, Time and Attendees, a heading, a rule between parts, a separator rule, a placeholder).
    enum LineRole: Equatable, Sendable {
        case prep(Int), other(Int), notes, synthesis
        case title, header, heading, partBreak, separator, placeholder
    }

    /// Every line's roles, empty for a blank line or frontmatter. Each other line has exactly one: nothing in a
    /// meeting file is hidden from the page or shown twice.
    static func lineRoles(in text: String) -> [[LineRole]] {
        let file = MeetingFile(text: text)
        let scan = Scan(text)
        var roles = [[LineRole]](repeating: [], count: scan.count)
        for (index, part) in file.prep.enumerated() { for line in part.lines { roles[line].append(.prep(index)) } }
        for (index, part) in file.others.enumerated() { for line in part.lines { roles[line].append(.other(index)) } }
        if let notes = file.notesLines { for line in scan.trimmed(notes) { roles[line].append(.notes) } }
        if let synthesis = scan.synthesisContent { for line in synthesis { roles[line].append(.synthesis) } }
        for line in scan.bodyStart..<scan.count where roles[line].isEmpty && !scan.isBlank(line) {
            if line == scan.titleIndex {
                roles[line].append(.title)
            } else if scan.headerLines.contains(line) {
                roles[line].append(.header)
            } else if scan.placeholderLines.contains(line) {
                roles[line].append(.placeholder)
            } else if let level = scan.level(line), level <= 3 {
                roles[line].append(.heading)
            } else if scan.isRule(line), scan.partsRegion.contains(line) {
                roles[line].append(.partBreak)
            } else if scan.separators.contains(line) {
                roles[line].append(.separator)
            }
        }
        return roles
    }

    // MARK: - Editing

    /// One edit of a Prep part: open it on the part as the file was read, then hand every change to `write`
    /// with the file's current text. One session per edit; when `write` returns nil, stop and reload; when the
    /// edit ends, read the file again.
    struct PartEdit: Sendable {
        private var lines: Range<Int>
        private var expected: [String]
        /// The first non-blank line above the part (its heading, or the rule an unheaded part follows).
        private let above: String?

        /// Nil when `text` no longer holds `part` where it was read.
        init?(part: PrepPart, in text: String) {
            let all = text.components(separatedBy: "\n")
            guard part.lines.upperBound <= all.count,
                  all[part.lines].map(MeetingFile.withoutCR) == MeetingFile.bodyLines(part.body) else { return nil }
            lines = part.lines
            expected = MeetingFile.bodyLines(part.body)
            above = MeetingFile.line(above: part.lines.lowerBound, in: all)
        }

        /// `text` with the part's lines replaced by `body`'s, every other byte kept (the prototype's `editSec`).
        /// Nil when the lines are past the end, no longer hold what this session wrote last, or no longer sit
        /// under the line they sat under.
        mutating func write(_ body: String, into text: String) -> String? {
            let all = text.components(separatedBy: "\n")
            guard lines.upperBound <= all.count, all[lines].map(MeetingFile.withoutCR) == expected,
                  MeetingFile.line(above: lines.lowerBound, in: all) == above else { return nil }
            let new = MeetingFile.bodyLines(body)
            let written = MeetingFile.splice(new, into: lines, of: all)
            lines = written.lines
            expected = new
            return written.text
        }
    }

    /// One edit of the Notes box: open it on the file as read, then hand every change to `write` with the
    /// file's current text. One session per edit; when `write` returns nil, stop and reload; when the edit ends,
    /// read the file again.
    struct NotesEdit: Sendable {
        /// Nil until the file has a `## Notes` section.
        private var lines: Range<Int>?
        private var expected: [String]
        /// The Notes lines as the session found them, put back as they were when the notes return to what they
        /// were.
        private var original: (raw: [String], notes: [String])?

        private init(lines: Range<Int>?, expected: [String], original: (raw: [String], notes: [String])?) {
            self.lines = lines
            self.expected = expected
            self.original = original
        }

        /// Locates the Notes lines, once.
        static func open(in text: String) -> NotesEdit {
            let file = MeetingFile(text: text)
            guard let region = file.notesLines else { return NotesEdit(lines: nil, expected: [], original: nil) }
            let notes = MeetingFile.bodyLines(file.notes)
            return NotesEdit(lines: region, expected: notes,
                             original: (Array(text.components(separatedBy: "\n")[region]), notes))
        }

        /// `text` with the Notes body set to `notes`; only the Notes lines change. The placeholder under
        /// `## Notes` stays first and the notes follow it; notes that start with a comment line get the
        /// template's placeholder above them when the section has none, so the comment stays a note. A file
        /// with no `## Notes` gets one on the first write that has text, with the template's placeholder, before
        /// `## Synthesis` (after a blank line; preceded by a `***` line when the file separates its parts with
        /// `***`), or at the end when there is no Synthesis either. Nil when the Notes lines are past the end,
        /// no longer sit under `## Notes` or its placeholder, no longer hold what this session wrote last, or a
        /// `## Notes` appeared since the session opened on a file without one.
        mutating func write(_ notes: String, into text: String) -> String? {
            let new = MeetingFile.bodyLines(notes)
            guard let lines else {
                let scan = Scan(text)
                guard scan.notesIndex == nil else { return nil }
                guard !new.isEmpty else { return text }
                let added = MeetingFile.addingNotes(new, to: scan)
                guard let region = MeetingFile(text: added).notesLines else { return nil }
                self.lines = region
                expected = new
                return added
            }
            var all = text.components(separatedBy: "\n")
            guard MeetingFile.notesRange(lines, in: all, holds: expected) else { return nil }
            if new == expected { return text }
            var range = lines
            if let original, new == original.notes {
                all.replaceSubrange(range, with: original.raw)
                self.lines = range.lowerBound..<(range.lowerBound + original.raw.count)
                expected = new
                return all.joined(separator: "\n")
            }
            if let first = new.first, first.trimmingCharacters(in: .whitespaces).hasPrefix("<!--"),
               Scan.opensNotes(MeetingFile.withoutCR(all[range.lowerBound - 1])) {
                let inserted = MeetingFile.splice(["", MeetingFile.notesPlaceholder],
                                                  into: range.lowerBound..<range.lowerBound, of: all)
                all = inserted.text.components(separatedBy: "\n")
                range = (range.lowerBound + 2)..<(range.upperBound + 2)
            }
            let rendered: [String]
            if new.isEmpty {
                rendered = range.upperBound == all.count && range.isEmpty ? [] : [""]
            } else {
                rendered = [""] + new + [""]
            }
            let written = MeetingFile.splice(rendered, into: range, of: all)
            self.lines = written.lines
            expected = new
            return written.text
        }
    }

    /// The template's Notes placeholder (`plugin/phases/core/meeting-prep.md`).
    private static let notesPlaceholder = "<!-- Write your notes here during or after the meeting -->"

    /// Whether `lines` still sits under `## Notes` or its placeholder, ends at a rule, a `#`/`##` heading or the
    /// end, and holds `expected` between blank lines.
    private static func notesRange(_ lines: Range<Int>, in all: [String], holds expected: [String]) -> Bool {
        guard lines.lowerBound > 0, lines.upperBound <= all.count else { return false }
        let before = withoutCR(all[lines.lowerBound - 1]).trimmingCharacters(in: .whitespaces)
        guard Scan.opensNotes(before) || before.hasSuffix("-->") else { return false }
        if lines.upperBound < all.count {
            let after = withoutCR(all[lines.upperBound])
            guard Scan.isThematicBreak(after) || (Scan.headingLevel(after).map { $0 <= 2 } ?? false) else {
                return false
            }
        }
        return bodyLines(all[lines].joined(separator: "\n")) == expected
    }

    /// The first non-blank line above `index`, without its "\r".
    private static func line(above index: Int, in all: [String]) -> String? {
        (0..<min(index, all.count)).last { !all[$0].allSatisfy(\.isWhitespace) }.map { withoutCR(all[$0]) }
    }

    /// `body` split into lines, any "\r" dropped, blank lines at either end left out.
    private static func bodyLines(_ body: String) -> [String] {
        var lines = body.components(separatedBy: "\n").map(withoutCR)
        while let first = lines.first, first.allSatisfy(\.isWhitespace) { lines.removeFirst() }
        while let last = lines.last, last.allSatisfy(\.isWhitespace) { lines.removeLast() }
        return lines
    }

    private static func withoutCR(_ line: String) -> String { line.hasSuffix("\r") ? String(line.dropLast()) : line }

    /// `all` (the text's "\n"-separated lines) with `range` replaced by `new` (lines without "\r"), joined; every
    /// other byte kept. Line endings: replacing as many lines as there were, each keeps its own; otherwise the new
    /// lines take the ending of the line before the range (the file's majority at its start), except a line that
    /// becomes the file's last, which has none.
    private static func splice(_ new: [String], into range: Range<Int>,
                               of all: [String]) -> (text: String, lines: Range<Int>) {
        var all = all
        var lines: [String]
        if new.count == range.count {
            lines = zip(new, all[range]).map { $1.hasSuffix("\r") ? $0 + "\r" : $0 }
        } else {
            let lower = range.lowerBound
            let crlf: Bool
            if lower > 0, lower - 1 < all.count - 1 {
                crlf = all[lower - 1].hasSuffix("\r")
            } else {
                let broken = all.dropLast()
                crlf = !broken.isEmpty && broken.filter { $0.hasSuffix("\r") }.count * 2 > broken.count
            }
            lines = new.map { crlf ? $0 + "\r" : $0 }
            if range.upperBound == all.count, let last = lines.indices.last { lines[last] = new[last] }
            // Text added after a last line that had no line break gives it one.
            if crlf, lower == all.count, lower > 0, !new.isEmpty, !all[lower - 1].hasSuffix("\r") {
                all[lower - 1] += "\r"
            }
        }
        all.replaceSubrange(range, with: lines)
        return (all.joined(separator: "\n"), range.lowerBound..<(range.lowerBound + lines.count))
    }

    private static func addingNotes(_ noteLines: [String], to scan: Scan) -> String {
        let all = scan.text.components(separatedBy: "\n")
        let notes = ["## Notes", "", notesPlaceholder, ""] + noteLines + [""]
        if let synthesisIndex = scan.synthesisIndex {
            let previous = (scan.bodyStart..<synthesisIndex).last { !scan.isBlank($0) }
            if let previous, scan.isRule(previous) {
                // A rule of the same kind goes first; the existing one stays between the notes and Synthesis.
                return splice([scan.plain[previous], ""] + notes, into: previous..<previous, of: all).text
            }
            var block = scan.usesStarRules ? ["***", ""] + notes : notes
            if let previous, previous == synthesisIndex - 1 { block = [""] + block }
            return splice(block, into: synthesisIndex..<synthesisIndex, of: all).text
        }
        let last = scan.count - 1
        if scan.plain[last].isEmpty {
            // The text ends with a line break: the block takes the empty last line's place.
            let block = last > 0 && !scan.isBlank(last - 1) ? [""] + notes : notes
            return splice(block, into: last..<scan.count, of: all).text
        }
        return splice([""] + notes, into: scan.count..<scan.count, of: all).text
    }

    /// The title without a trailing " \u{2014} YYYY-MM-DD" or " - YYYY-MM-DD"; "" when it is only that date.
    private static func withoutDate(_ title: String) -> String {
        let date = title.suffix(10)
        let isDate = date.count == 10 && date.enumerated().allSatisfy { offset, character in
            offset == 4 || offset == 7 ? character == "-" : character.isASCII && character.isNumber
        }
        guard isDate else { return title }
        let rest = title.dropLast(10)
        for separator in ["\u{2014} ", "- "] {
            if rest == separator { return "" }
            if rest.hasSuffix(" " + separator) {
                return String(rest.dropLast(separator.count + 1)).trimmingCharacters(in: .whitespaces)
            }
        }
        return title
    }
}

// MARK: - Reading

/// One pass over a meeting file's lines: what each line is, and where the title and the sections start.
private nonisolated struct Scan {
    let text: String
    /// The lines without a trailing "\r".
    let plain: [String]
    /// The first line after the frontmatter.
    let bodyStart: Int
    /// Each line's heading level, nil for a line that is not a heading (or sits in a code block or frontmatter).
    private let levels: [Int?]
    /// Whether each line is a thematic break outside a code block.
    private let rules: [Bool]
    let titleIndex: Int?
    let prepIndex: Int?
    let notesIndex: Int?
    let synthesisIndex: Int?
    /// Every `#` and `##` heading outside Notes, the title left out, in order.
    let sectionStarts: [Int]
    /// The first section start, or the end.
    var firstSection: Int { sectionStarts.first ?? count }
    let header: (time: String?, attendees: String?, contentStart: Int)
    /// The title, Time and Attendees lines.
    let headerLines: Set<Int>
    let notesRegion: Range<Int>?
    /// Synthesis without its placeholder and its separator, trimmed.
    let synthesisContent: Range<Int>?
    /// The comment lines directly under `## Notes` and `## Synthesis`.
    let placeholderLines: Set<Int>
    /// Where parts are read: `## Prep`'s section, or the body before Notes and Synthesis when there is none.
    let partsRegion: Range<Int>

    var count: Int { plain.count }
    var usesStarRules: Bool {
        plain.indices.contains { rules[$0] && plain[$0].trimmingCharacters(in: .whitespaces) == "***" }
    }

    init(_ text: String) {
        self.text = text
        let plain = text.components(separatedBy: "\n").map { $0.hasSuffix("\r") ? String($0.dropLast()) : $0 }
        self.plain = plain
        let count = plain.count
        let bodyStart = count - TaskContextNote.splitFrontmatter(text).body.components(separatedBy: "\n").count
        self.bodyStart = bodyStart

        // Fenced code: an opener, then a closer with at least as many of its characters and nothing else. A
        // structural heading (`## Prep`, `## Notes`, `## Synthesis`) comes first: the opener is plain text, and
        // what follows it is read as usual. Any other heading inside a closed fence is code.
        var fenced = [Bool](repeating: false, count: count)
        var index = bodyStart
        while index < count {
            guard let opener = Self.fence(plain[index]) else { index += 1; continue }
            var end: Int?
            for next in (index + 1)..<max(index + 1, count) {
                if Self.isStructural(plain[next]) { break }
                if let closer = Self.fence(plain[next]), closer.marker == opener.marker,
                   closer.length >= opener.length, closer.info.isEmpty {
                    end = next
                    break
                }
            }
            guard let end else { index += 1; continue }
            for line in index...end { fenced[line] = true }
            index = end + 1
        }
        var levels = [Int?](repeating: nil, count: count)
        var rules = [Bool](repeating: false, count: count)
        for line in bodyStart..<count where !fenced[line] {
            levels[line] = Self.headingLevel(plain[line])
            rules[line] = Self.isThematicBreak(plain[line])
        }
        self.levels = levels
        self.rules = rules

        func named(_ name: String, _ line: Int) -> Bool {
            levels[line] == 2 && Self.headingName(plain[line]).caseInsensitiveCompare(name) == .orderedSame
        }
        let notesIndex = plain.indices.first { named("Notes", $0) }
        let notesEnd = notesIndex.map { start in ((start + 1)..<count).first { named("Synthesis", $0) } ?? count }
        func outsideNotes(_ line: Int) -> Bool {
            guard let notesIndex, let notesEnd else { return true }
            return line <= notesIndex || line >= notesEnd
        }
        let headings = plain.indices.filter { outsideNotes($0) && (levels[$0].map { $0 <= 2 } ?? false) }
        let firstSecond = headings.first { levels[$0] == 2 }
        let titleIndex = headings.first { levels[$0] == 1 && $0 < (firstSecond ?? count) }
        self.titleIndex = titleIndex
        self.notesIndex = notesIndex
        prepIndex = headings.first { named("Prep", $0) }
        synthesisIndex = headings.first { named("Synthesis", $0) }
        let sectionStarts = headings.filter { $0 != titleIndex }
        self.sectionStarts = sectionStarts

        // Time and Attendees sit between the title and the first section.
        let introEnd = sectionStarts.first ?? count
        var time: String?, attendees: String?
        var headerLines = Set<Int>()
        if let titleIndex { headerLines.insert(titleIndex) }
        for line in bodyStart..<max(bodyStart, introEnd) where !fenced[line] {
            if let value = Self.value(of: "**Time:**", in: plain[line]), time == nil {
                time = value.isEmpty ? nil : value
                headerLines.insert(line)
            } else if let value = Self.value(of: "**Attendees:**", in: plain[line]), attendees == nil {
                attendees = value.isEmpty ? nil : value
                headerLines.insert(line)
            }
        }
        // Text above the last header line would be hidden: then the intro starts at the top.
        var contentStart = (headerLines.max() ?? (bodyStart - 1)) + 1
        if (bodyStart..<contentStart).contains(where: {
            !headerLines.contains($0) && !plain[$0].allSatisfy(\.isWhitespace)
        }) { contentStart = bodyStart }
        header = (time, attendees, contentStart)
        self.headerLines = headerLines

        // Notes: after the placeholder, up to the separator rule (the last non-blank line before
        // `## Synthesis`) or Synthesis or the end.
        var placeholderLines = Set<Int>()
        if let notesIndex, let notesEnd {
            let placeholder = Self.placeholder(plain, after: notesIndex, before: notesEnd)
            placeholderLines.formUnion(placeholder)
            let start = placeholder.upperBound
            let end = notesEnd < count ? Self.separator(plain, before: notesEnd, from: start) ?? notesEnd : notesEnd
            notesRegion = start..<max(start, end)
        } else {
            notesRegion = nil
        }
        func sectionEnd(_ index: Int) -> Int { sectionStarts.first { $0 > index } ?? count }
        if let synthesisIndex {
            let end = sectionEnd(synthesisIndex)
            let placeholder = Self.placeholder(plain, after: synthesisIndex, before: end)
            placeholderLines.formUnion(placeholder)
            let start = placeholder.upperBound
            let content = start..<max(start, end < count ? Self.separator(plain, before: end, from: start) ?? end : end)
            var lower = content.lowerBound, upper = content.upperBound
            while lower < upper, plain[lower].allSatisfy(\.isWhitespace) { lower += 1 }
            while upper > lower, plain[upper - 1].allSatisfy(\.isWhitespace) { upper -= 1 }
            synthesisContent = lower..<upper
        } else {
            synthesisContent = nil
        }
        self.placeholderLines = placeholderLines
        if let prepIndex {
            partsRegion = (prepIndex + 1)..<sectionEnd(prepIndex)
        } else {
            let end = [notesIndex, synthesisIndex].compactMap { $0 }.min() ?? count
            partsRegion = bodyStart..<max(bodyStart, end)
        }
    }

    /// The comment lines directly under the heading at `heading` (blank lines before them allowed, no blank line
    /// between them), before `end`: an empty range after the heading when there are none.
    static func placeholder(_ plain: [String], after heading: Int, before end: Int) -> Range<Int> {
        var line = heading + 1
        while line < end, plain[line].allSatisfy(\.isWhitespace) { line += 1 }
        let first = line
        while line < end, let close = commentEnd(plain, at: line, before: end) { line = close + 1 }
        return line == first ? (heading + 1)..<(heading + 1) : first..<line
    }

    /// The last non-blank line in `start..<end` when it is a rule: the separator before the heading at `end`.
    static func separator(_ plain: [String], before end: Int, from start: Int) -> Int? {
        guard start < end, let last = (start..<end).last(where: { !plain[$0].allSatisfy(\.isWhitespace) }),
              isThematicBreak(plain[last]) else { return nil }
        return last
    }

    func separator(before end: Int, from start: Int) -> Int? {
        end < count ? Self.separator(plain, before: end, from: start) : nil
    }

    /// Every separator rule: before `## Synthesis` after Notes, and at the end of Synthesis and other sections.
    var separators: Set<Int> {
        var lines = Set<Int>()
        if let notesRegion, notesRegion.upperBound < count, Self.isThematicBreak(plain[notesRegion.upperBound]) {
            lines.insert(notesRegion.upperBound)
        }
        for start in sectionStarts where start != notesIndex {
            if let rule = separator(before: sectionEnd(start), from: start + 1) { lines.insert(rule) }
        }
        return lines
    }

    static func opensNotes(_ line: String) -> Bool {
        headingLevel(line) == 2 && headingName(line).caseInsensitiveCompare("Notes") == .orderedSame
    }

    func level(_ index: Int) -> Int? { levels[index] }
    func isRule(_ index: Int) -> Bool { rules[index] }
    func isBlank(_ index: Int) -> Bool { plain[index].allSatisfy(\.isWhitespace) }
    func headingText(_ index: Int) -> String? { levels[index] == nil ? nil : Self.headingName(plain[index]) }

    /// The end of the `#` or `##` section whose heading is at `index`: the next section start, or the end.
    func sectionEnd(_ index: Int) -> Int {
        return sectionStarts.first { $0 > index } ?? count
    }

    /// The parts of `region`: a part starts at a line `startsPart` accepts and ends at the next one, a `#`-`###`
    /// heading or a rule; text from `start` to the first of them, and after a rule or the title, is a part
    /// without a heading.
    func parts(in region: Range<Int>, from start: Int, startsPart: (Int) -> Bool) -> [MeetingFile.PrepPart] {
        var parts: [MeetingFile.PrepPart] = []
        func ends(_ line: Int) -> Bool { rules[line] || (levels[line].map { $0 <= 3 } ?? false) }
        func end(after line: Int) -> Int { ((line)..<region.upperBound).first(where: ends) ?? region.upperBound }
        if start < region.upperBound,
           let part = part(heading: nil, lines: start..<end(after: start), keepEmpty: false) { parts.append(part) }
        for line in region where line >= start {
            if startsPart(line) {
                if let part = part(heading: headingText(line), lines: (line + 1)..<end(after: line + 1),
                                   keepEmpty: true) { parts.append(part) }
            } else if rules[line] || line == titleIndex,
                      let part = part(heading: nil, lines: (line + 1)..<end(after: line + 1), keepEmpty: false) {
                parts.append(part)
            }
        }
        return parts
    }

    func part(heading: String?, lines: Range<Int>, keepEmpty: Bool) -> MeetingFile.PrepPart? {
        guard lines.lowerBound <= lines.upperBound else { return nil }
        let trimmed = trimmed(lines)
        guard keepEmpty || !trimmed.isEmpty else { return nil }
        return MeetingFile.PrepPart(heading: heading, lines: trimmed, body: plain[trimmed].joined(separator: "\n"))
    }

    /// `range` without blank lines at either end; an empty range at its start when nothing is left.
    func trimmed(_ range: Range<Int>) -> Range<Int> {
        var lower = range.lowerBound, upper = range.upperBound
        while lower < upper, isBlank(lower) { lower += 1 }
        while upper > lower, isBlank(upper - 1) { upper -= 1 }
        return lower < upper ? lower..<upper : range.lowerBound..<range.lowerBound
    }

    /// The last line of an HTML comment that starts at `line` and fills its lines: `<!--` at the start, `-->` at
    /// the end of the line that closes it, before `end`. Nil when the line opens no comment, the comment never
    /// closes, or text follows it on its closing line (then it is text).
    static func commentEnd(_ plain: [String], at line: Int, before end: Int) -> Int? {
        let first = plain[line].trimmingCharacters(in: .whitespaces)
        guard first.hasPrefix("<!--") else { return nil }
        if first.dropFirst(4).contains("-->") { return first.hasSuffix("-->") ? line : nil }
        guard let close = ((line + 1)..<max(line + 1, end)).first(where: { plain[$0].contains("-->") }) else {
            return nil
        }
        return plain[close].trimmingCharacters(in: .whitespaces).hasSuffix("-->") ? close : nil
    }

    /// Whether the line is a `## Prep`, `## Notes` or `## Synthesis` heading.
    static func isStructural(_ line: String) -> Bool {
        guard headingLevel(line) == 2 else { return false }
        let name = headingName(line)
        return ["Prep", "Notes", "Synthesis"].contains { name.caseInsensitiveCompare($0) == .orderedSame }
    }

    /// The value after `label` when the line starts with it.
    static func value(of label: String, in line: String) -> String? {
        let line = line.trimmingCharacters(in: .whitespaces)
        guard line.hasPrefix(label) else { return nil }
        return line.dropFirst(label.count).trimmingCharacters(in: .whitespaces)
    }

    /// Up to three spaces of indent.
    private static func unindented(_ line: String) -> Substring? {
        let spaces = line.prefix { $0 == " " }.count
        return spaces <= 3 ? line.dropFirst(spaces) : nil
    }

    /// 1 to 6 for an ATX heading (`#`s then a space or the line's end), nil otherwise.
    static func headingLevel(_ line: String) -> Int? {
        guard let line = unindented(line) else { return nil }
        let hashes = line.prefix { $0 == "#" }.count
        guard (1...6).contains(hashes) else { return nil }
        let rest = line.dropFirst(hashes)
        return rest.isEmpty || rest.first == " " || rest.first == "\t" ? hashes : nil
    }

    /// The heading's text without its `#`s, opening or closing.
    static func headingName(_ line: String) -> String {
        var name = (unindented(line) ?? Substring(line)).drop { $0 == "#" }.trimmingCharacters(in: .whitespaces)
        if name.allSatisfy({ $0 == "#" }) { return "" }
        let closing = name.reversed().prefix { $0 == "#" }.count
        if closing > 0, name.dropLast(closing).last == " " {
            name = String(name.dropLast(closing)).trimmingCharacters(in: .whitespaces)
        }
        return name
    }

    /// Three or more `*`, `-` or `_` of one kind, spaces allowed between them.
    static func isThematicBreak(_ line: String) -> Bool {
        guard let line = unindented(line) else { return false }
        let marks = line.filter { $0 != " " && $0 != "\t" }
        guard marks.count >= 3, let first = marks.first, "*-_".contains(first) else { return false }
        return marks.allSatisfy { $0 == first }
    }

    /// A code fence: three or more backticks or tildes, then its info string.
    private static func fence(_ line: String) -> (marker: Character, length: Int, info: String)? {
        guard let line = unindented(line), let marker = line.first, marker == "`" || marker == "~" else { return nil }
        let length = line.prefix { $0 == marker }.count
        guard length >= 3 else { return nil }
        let info = line.dropFirst(length).trimmingCharacters(in: .whitespaces)
        if marker == "`", info.contains("`") { return nil }
        return (marker, length, info)
    }
}
