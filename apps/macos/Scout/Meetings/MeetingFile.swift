import Foundation

/// A dated meeting file (`knowledge-base/<space>/meetings/<slug>/YYYY-MM-DD.md`) read into the parts the meeting
/// page shows, and the line-exact edits it writes back. The template is the meeting-prep phase's
/// (`plugin/phases/core/meeting-prep.md`): a title, Time and Attendees, `## Prep` with `###` parts, `## Notes`
/// and `## Synthesis`, separated by `***` rules.
nonisolated struct MeetingFile: Equatable, Sendable {
    /// A `###` subsection of `## Prep` (or, in a file without `## Prep`, a headed part of the body before Notes
    /// and Synthesis): the prototype's "section" (`docSections`).
    struct PrepPart: Equatable, Sendable {
        /// The heading's text without its `#`s; nil for lines before the first heading.
        let heading: String?
        /// The part's body lines (0-based, end exclusive), blank lines at either end left out. A part with no text
        /// has an empty range at the line after its heading.
        let lines: Range<Int>
        /// Those lines joined with "\n", comment lines included (a part's editor shows them).
        let body: String
    }

    /// The `# ` heading without a trailing " \u{2014} YYYY-MM-DD" (or " - YYYY-MM-DD"); nil when there is none.
    let title: String?
    /// `**Time:**` and `**Attendees:**` values, trimmed; nil when absent.
    let time: String?
    let attendees: String?
    /// Whether the file has a `## Prep` heading.
    let hasPrep: Bool
    let prep: [PrepPart]
    /// The `## Notes` body without HTML comment lines (`<!--` through `-->`, one line or several), blank lines at
    /// either end left out; "" when there is no Notes heading or nothing under it.
    let notes: String
    /// Non-blank lines of `notes` (a row's "2 notes").
    let noteCount: Int
    /// The `## Synthesis` body without HTML comment lines, trimmed; "" when not written.
    let synthesis: String

    /// Frontmatter (a leading `---` block) is skipped for parsing, never removed. Lines split on "\n"; a "\r" at a
    /// line's end is ignored when matching and kept when writing. A part ends at the next `#`, `##` or `###`
    /// heading or a thematic break (`***`, `---`, `___`); `####` and deeper stay inside the part. Lines inside a
    /// fenced code block are never headings, rules or comments.
    init(text: String) {
        let scan = Scan(text)
        title = scan.titleIndex.flatMap { scan.headingText($0) }.map(Self.withoutDate)

        // Time and Attendees sit between the title and the first section heading.
        let headerEnd = scan.firstIndex(from: scan.bodyStart) { scan.level($0).map { $0 >= 2 } ?? false }
            ?? scan.count
        var time: String?, attendees: String?
        var lastHeaderLine = scan.titleIndex
        for index in scan.bodyStart..<headerEnd {
            if time == nil, let value = scan.value(of: "**Time:**", at: index) { time = value; lastHeaderLine = index }
            if attendees == nil, let value = scan.value(of: "**Attendees:**", at: index) {
                attendees = value
                lastHeaderLine = index
            }
        }
        self.time = time
        self.attendees = attendees

        hasPrep = scan.prepIndex != nil
        var parts: [PrepPart] = []
        func addPart(heading: String?, from start: Int, regionEnd: Int, keepEmpty: Bool) {
            let end = scan.firstIndex(from: start, before: regionEnd) { scan.endsPart($0) } ?? regionEnd
            let lines = scan.trimmed(start..<end)
            guard keepEmpty || !lines.isEmpty else { return }
            parts.append(PrepPart(heading: heading, lines: lines, body: scan.joined(lines)))
        }
        let region: Range<Int>
        let startsPart: (Int) -> Bool
        let unheadedStart: Int
        if let prepIndex = scan.prepIndex {
            let end = scan.firstIndex(from: prepIndex + 1) { scan.level($0).map { $0 <= 2 } ?? false } ?? scan.count
            region = (prepIndex + 1)..<end
            startsPart = { scan.level($0) == 3 }
            unheadedStart = prepIndex + 1
        } else {
            let end = [scan.notesIndex, scan.synthesisIndex].compactMap { $0 }.min() ?? scan.count
            region = scan.bodyStart..<max(scan.bodyStart, end)
            startsPart = { scan.level($0).map { $0 == 2 || $0 == 3 } ?? false }
            unheadedStart = min(max(scan.bodyStart, (lastHeaderLine ?? scan.bodyStart - 1) + 1), region.upperBound)
        }
        addPart(heading: nil, from: unheadedStart, regionEnd: region.upperBound, keepEmpty: false)
        for index in region where startsPart(index) {
            addPart(heading: scan.headingText(index), from: index + 1, regionEnd: region.upperBound, keepEmpty: true)
        }
        prep = parts

        notes = scan.notesIndex.map { scan.uncommented(scan.section(after: $0)).joined(separator: "\n") } ?? ""
        noteCount = notes.split(separator: "\n").filter { !$0.allSatisfy(\.isWhitespace) }.count
        synthesis = scan.synthesisIndex.map { scan.uncommented(scan.section(after: $0)).joined(separator: "\n") } ?? ""
    }

    /// `text` with `lines` replaced by `body`'s lines, and the range those lines now take, so an open editor
    /// can keep replacing its own lines while the part grows or shrinks (the prototype's `editSec`).
    static func replacing(lines: Range<Int>, in text: String, with body: String) -> (text: String, lines: Range<Int>) {
        splice(bodyLines(body), into: lines, of: text)
    }

    /// `text` with the Notes body set to `notes`. Comment lines under `## Notes` stay first, the notes follow
    /// them. With no `## Notes`, one is added before `## Synthesis` (after a blank line; preceded by a `***` line
    /// when the file separates its parts with `***`), or at the end when there is no Synthesis either.
    static func replacingNotes(in text: String, with notes: String) -> String {
        let scan = Scan(text)
        let noteLines = bodyLines(notes)
        guard let notesIndex = scan.notesIndex else {
            return noteLines.isEmpty ? text : addingNotes(noteLines, to: scan)
        }
        let section = (notesIndex + 1)..<scan.sectionEnd(after: notesIndex)
        let commentLines = scan.commentLines(in: section)
        let comments = section.filter { commentLines.contains($0) }
        let firstWritten = section.first { !scan.isBlank($0) && !commentLines.contains($0) }
        if let lastComment = comments.last, let firstWritten, firstWritten < lastComment {
            // Notes above a comment: the section is rebuilt with the comments first.
            var rebuilt = [""] + comments.map { scan.plain[$0] }
            if !noteLines.isEmpty { rebuilt += [""] + noteLines }
            if section.upperBound < scan.count || scan.plain[section.upperBound - 1].isEmpty { rebuilt.append("") }
            return splice(rebuilt, into: section, of: text).text
        }
        let anchor = (comments.last ?? notesIndex) + 1
        let written = scan.trimmed(anchor..<section.upperBound)
        if !written.isEmpty {
            // Clearing the notes also drops the blank lines that separated them from the comment.
            let range = noteLines.isEmpty ? anchor..<written.upperBound : written
            return splice(noteLines, into: range, of: text).text
        }
        guard !noteLines.isEmpty else { return text }
        var block = [""] + noteLines
        if anchor < scan.count, !scan.isBlank(anchor) { block.append("") }
        return splice(block, into: anchor..<anchor, of: text).text
    }

    // MARK: - Writing

    /// `body` split into lines, any "\r" dropped, blank lines at either end left out.
    private static func bodyLines(_ body: String) -> [String] {
        var lines = body.components(separatedBy: "\n").map { $0.hasSuffix("\r") ? String($0.dropLast()) : $0 }
        while let first = lines.first, first.allSatisfy(\.isWhitespace) { lines.removeFirst() }
        while let last = lines.last, last.allSatisfy(\.isWhitespace) { lines.removeLast() }
        return lines
    }

    /// `text` with the lines in `range` replaced by `new` (lines without "\r"), every other byte kept. When most
    /// of the file's lines end in "\r", the new lines do too, except one that becomes the file's last.
    private static func splice(_ new: [String], into range: Range<Int>,
                               of text: String) -> (text: String, lines: Range<Int>) {
        var all = text.components(separatedBy: "\n")
        let lower = min(max(range.lowerBound, 0), all.count)
        let upper = min(max(range.upperBound, lower), all.count)
        let broken = all.dropLast()
        let crlf = !broken.isEmpty && broken.filter { $0.hasSuffix("\r") }.count * 2 > broken.count
        var lines = new
        if crlf {
            let endsFile = upper == all.count
            lines = new.enumerated().map { offset, line in
                endsFile && offset == new.count - 1 ? line : line + "\r"
            }
            // Text added after a last line that had no line break gives it one.
            if lower == all.count, !new.isEmpty, lower > 0, !all[lower - 1].hasSuffix("\r") {
                all[lower - 1] += "\r"
            }
        }
        all.replaceSubrange(lower..<upper, with: lines)
        return (all.joined(separator: "\n"), lower..<(lower + lines.count))
    }

    private static func addingNotes(_ noteLines: [String], to scan: Scan) -> String {
        let notes = ["## Notes", ""] + noteLines + [""]
        if let synthesisIndex = scan.synthesisIndex {
            let previous = (scan.bodyStart..<synthesisIndex).last { !scan.isBlank($0) }
            if let previous, scan.isRule(previous) {
                // A rule of the same kind goes first; the existing one stays between the notes and Synthesis.
                return splice([scan.plain[previous], ""] + notes, into: previous..<previous, of: scan.text).text
            }
            var block = scan.usesStarRules ? ["***", ""] + notes : notes
            if let previous, previous == synthesisIndex - 1 { block = [""] + block }
            return splice(block, into: synthesisIndex..<synthesisIndex, of: scan.text).text
        }
        let last = scan.count - 1
        if scan.plain[last].isEmpty {
            // The text ends with a line break: the block takes the empty last line's place.
            let block = last > 0 && !scan.isBlank(last - 1) ? [""] + notes : notes
            return splice(block, into: last..<scan.count, of: scan.text).text
        }
        return splice([""] + notes, into: scan.count..<scan.count, of: scan.text).text
    }

    /// The title without a trailing " \u{2014} YYYY-MM-DD" or " - YYYY-MM-DD".
    private static func withoutDate(_ title: String) -> String {
        for separator in [" \u{2014} ", " - "] {
            guard let range = title.range(of: separator, options: .backwards) else { continue }
            let date = title[range.upperBound...]
            let shape = date.count == 10 && date.enumerated().allSatisfy { offset, character in
                offset == 4 || offset == 7 ? character == "-" : character.isASCII && character.isNumber
            }
            if shape { return String(title[..<range.lowerBound]).trimmingCharacters(in: .whitespaces) }
        }
        return title
    }
}

// MARK: - Reading

/// One pass over a meeting file's lines: what each line is, and where the title and the three sections start.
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

    var count: Int { plain.count }
    var usesStarRules: Bool {
        plain.indices.contains { rules[$0] && plain[$0].trimmingCharacters(in: .whitespaces) == "***" }
    }

    init(_ text: String) {
        self.text = text
        let raw = text.components(separatedBy: "\n")
        let plain = raw.map { $0.hasSuffix("\r") ? String($0.dropLast()) : $0 }
        self.plain = plain
        let bodyStart = raw.count - TaskContextNote.splitFrontmatter(text).body.components(separatedBy: "\n").count
        self.bodyStart = bodyStart
        var levels = [Int?](repeating: nil, count: raw.count)
        var rules = [Bool](repeating: false, count: raw.count)
        var fence: Character?
        for index in bodyStart..<raw.count {
            let line = plain[index].trimmingCharacters(in: .whitespaces)
            if let marker = line.first, marker == "`" || marker == "~",
               line.hasPrefix(String(repeating: marker, count: 3)) {
                if fence == nil { fence = marker } else if fence == marker { fence = nil }
                continue
            }
            guard fence == nil else { continue }
            levels[index] = Self.headingLevel(plain[index])
            rules[index] = Self.isThematicBreak(line)
        }
        self.levels = levels
        self.rules = rules
        func heading(_ name: String) -> Int? {
            raw.indices.first {
                levels[$0] == 2 && Self.text(of: plain[$0]).caseInsensitiveCompare(name) == .orderedSame
            }
        }
        titleIndex = raw.indices.first { levels[$0] == 1 }
        prepIndex = heading("Prep")
        notesIndex = heading("Notes")
        synthesisIndex = heading("Synthesis")
    }

    func level(_ index: Int) -> Int? { levels[index] }
    func isRule(_ index: Int) -> Bool { rules[index] }
    func isBlank(_ index: Int) -> Bool { plain[index].allSatisfy(\.isWhitespace) }
    func headingText(_ index: Int) -> String? { levels[index] == nil ? nil : Self.text(of: plain[index]) }

    /// Whether a Prep part ends at this line: a `#`, `##` or `###` heading, or a rule.
    func endsPart(_ index: Int) -> Bool { rules[index] || (levels[index].map { $0 <= 3 } ?? false) }

    /// The end of the `##` section whose heading is at `index`: the next `#` or `##` heading or rule.
    func sectionEnd(after index: Int) -> Int {
        firstIndex(from: index + 1) { rules[$0] || (levels[$0].map { $0 <= 2 } ?? false) } ?? count
    }

    func section(after index: Int) -> Range<Int> { (index + 1)..<sectionEnd(after: index) }

    func firstIndex(from start: Int, before end: Int? = nil, where matches: (Int) -> Bool) -> Int? {
        let end = end ?? count
        guard start < end else { return nil }
        return (start..<end).first(where: matches)
    }

    /// The value after `label` when the line starts with it.
    func value(of label: String, at index: Int) -> String? {
        let line = plain[index].trimmingCharacters(in: .whitespaces)
        guard line.hasPrefix(label) else { return nil }
        return line.dropFirst(label.count).trimmingCharacters(in: .whitespaces)
    }

    /// `range` without blank lines at either end; an empty range at its start when nothing is left.
    func trimmed(_ range: Range<Int>) -> Range<Int> {
        var lower = range.lowerBound, upper = range.upperBound
        while lower < upper, isBlank(lower) { lower += 1 }
        while upper > lower, isBlank(upper - 1) { upper -= 1 }
        return lower < upper ? lower..<upper : range.lowerBound..<range.lowerBound
    }

    func joined(_ range: Range<Int>) -> String { plain[range].joined(separator: "\n") }

    /// The lines of `range` that are not HTML comment lines, blank lines at either end left out.
    func uncommented(_ range: Range<Int>) -> [String] {
        let comments = commentLines(in: range)
        var kept = range.filter { !comments.contains($0) }.map { plain[$0] }
        while let first = kept.first, first.allSatisfy(\.isWhitespace) { kept.removeFirst() }
        while let last = kept.last, last.allSatisfy(\.isWhitespace) { kept.removeLast() }
        return kept
    }

    /// The lines of `range` that belong to an HTML comment starting a line (`<!--` through the line holding
    /// `-->`).
    func commentLines(in range: Range<Int>) -> Set<Int> {
        var lines = Set<Int>()
        var open = false
        for index in range {
            let trimmed = plain[index].trimmingCharacters(in: .whitespaces)
            if open {
                lines.insert(index)
                if trimmed.contains("-->") { open = false }
            } else if trimmed.hasPrefix("<!--") {
                lines.insert(index)
                open = !trimmed.dropFirst(4).contains("-->")
            }
        }
        return lines
    }

    /// 1 to 6 for an ATX heading (`#`s then a space or the line's end), nil otherwise.
    private static func headingLevel(_ line: String) -> Int? {
        let hashes = line.prefix { $0 == "#" }.count
        guard (1...6).contains(hashes) else { return nil }
        let rest = line.dropFirst(hashes)
        return rest.isEmpty || rest.first == " " || rest.first == "\t" ? hashes : nil
    }

    /// The heading's text without its `#`s.
    private static func text(of line: String) -> String {
        String(line.drop { $0 == "#" }).trimmingCharacters(in: .whitespaces)
    }

    /// Three or more `*`, `-` or `_` of one kind, spaces allowed between them.
    private static func isThematicBreak(_ line: String) -> Bool {
        let marks = line.filter { $0 != " " && $0 != "\t" }
        guard marks.count >= 3, let first = marks.first, "*-_".contains(first) else { return false }
        return marks.allSatisfy { $0 == first }
    }
}
