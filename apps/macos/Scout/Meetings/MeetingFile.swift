import Foundation

/// A dated meeting file (`knowledge-base/<space>/meetings/<slug>/YYYY-MM-DD.md`) read into the parts the meeting
/// page shows, and the line-exact edits it writes back. The template is the meeting-prep phase's
/// (`plugin/phases/core/meeting-prep.md`): a title, Time and Attendees, `## Prep` with `###` parts, `## Notes`
/// and `## Synthesis`, separated by `***` rules.
///
/// Editing: an editor opens on a range (a part's `lines`, or `notesLines`), and every write while it is open
/// goes through the range-taking writer with the range the previous write returned and the body it wrote as
/// `expected`. Nothing re-locates a part by parsing in the middle of an edit, so a line typed into it (a rule, a
/// heading, a comment, a code fence) cannot move its bounds. A nil result means the file no longer holds what
/// the editor wrote there: stop writing and reload. When the edit ends, read the file again with `init(text:)`.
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
    /// The `## Synthesis` body without HTML comment lines, trimmed; "" when not written.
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
            prep = scan.parts(in: (prepIndex + 1)..<scan.sectionEnd(prepIndex), from: prepIndex + 1) {
                scan.level($0) == 3
            }
        } else {
            let end = [scan.notesIndex, scan.synthesisIndex].compactMap { $0 }.min() ?? scan.count
            let region = scan.bodyStart..<max(scan.bodyStart, end)
            prep = scan.parts(in: region, from: min(max(introStart, region.lowerBound), region.upperBound)) {
                $0 != scan.titleIndex && (scan.level($0).map { $0 <= 3 } ?? false)
            }
        }
        let prepEnd = scan.prepIndex.map { scan.sectionEnd($0) }
            ?? [scan.notesIndex, scan.synthesisIndex].compactMap { $0 }.min() ?? scan.count
        for start in scan.sectionStarts where start != scan.prepIndex && start != scan.notesIndex
            && start != scan.synthesisIndex && (scan.prepIndex != nil || start >= prepEnd) {
            // A rule that is the section's last line separates it from the next one, as in the template.
            var end = scan.sectionEnd(start)
            if let last = ((start + 1)..<end).last(where: { !scan.isBlank($0) }), scan.isRule(last) { end = last }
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
        synthesis = scan.synthesisIndex.map { scan.uncommented((($0 + 1)..<scan.sectionEnd($0))) } ?? ""
    }

    // MARK: - Writing

    /// `text` with `lines` replaced by `body`'s lines, and the range those lines now take, so an open editor
    /// can keep replacing its own lines while the part grows or shrinks (the prototype's `editSec`). Nil when
    /// `lines` reaches past the end of `text`, does not hold `expected` (the body the editor last wrote or
    /// opened with), or, for a part with a `heading` (the part's own), is no longer under that heading: the file
    /// changed under the editor.
    static func replacing(lines: Range<Int>, in text: String, with body: String, expected: String,
                          heading: String?) -> (text: String, lines: Range<Int>)? {
        let all = text.components(separatedBy: "\n")
        guard lines.upperBound <= all.count,
              all[lines].map(Self.withoutCR) == bodyLines(expected) else { return nil }
        if let heading {
            // The part's heading must still be the first non-blank line above it.
            let above = (0..<lines.lowerBound).last { !all[$0].allSatisfy(\.isWhitespace) }.map { withoutCR(all[$0]) }
            guard let above, Scan.headingLevel(above) != nil, Scan.headingName(above) == heading else { return nil }
        }
        return splice(bodyLines(body), into: lines, of: all)
    }

    /// `text` with the Notes body set to `notes`, and the range to pass to the range-taking writer for the rest
    /// of the edit. The placeholder comment under `## Notes` stays first and the notes follow it. With no
    /// `## Notes`, one is added before `## Synthesis` (after a blank line; preceded by a `***` line when the file
    /// separates its parts with `***`), or at the end when there is no Synthesis either; when `notes` is empty
    /// too, the text is returned as it is and the range is nil. Writing the notes the file already shows returns
    /// the text unchanged.
    static func replacingNotes(in text: String, with notes: String) -> (text: String, lines: Range<Int>?) {
        let file = MeetingFile(text: text)
        guard let region = file.notesLines else {
            let noteLines = bodyLines(notes)
            guard !noteLines.isEmpty else { return (text, nil) }
            let added = addingNotes(noteLines, to: Scan(text))
            return (added, MeetingFile(text: added).notesLines)
        }
        guard let written = replacingNotes(lines: region, in: text, with: notes, expected: file.notes) else {
            return (text, region)
        }
        return (written.text, written.lines)
    }

    /// The Notes write an open Notes box makes on each change: `lines` is the range the previous write returned
    /// (or `notesLines` when the box opened), `expected` the notes it wrote then. Only those lines change. Nil
    /// when the range is past the end, is no longer under `## Notes` or its placeholder, or does not hold
    /// `expected`.
    static func replacingNotes(lines: Range<Int>, in text: String, with notes: String,
                               expected: String) -> (text: String, lines: Range<Int>)? {
        let all = text.components(separatedBy: "\n")
        let plain = all.map(Self.withoutCR)
        guard lines.upperBound <= all.count, lines.lowerBound > 0 else { return nil }
        let before = plain[lines.lowerBound - 1].trimmingCharacters(in: .whitespaces)
        let opensNotes = Scan.headingLevel(before) == 2 && Scan.headingName(before).caseInsensitiveCompare("Notes")
            == .orderedSame
        guard opensNotes || before.hasSuffix("-->") else { return nil }
        if lines.upperBound < all.count {
            let after = plain[lines.upperBound]
            guard Scan.isThematicBreak(after) || (Scan.headingLevel(after).map { $0 <= 2 } ?? false) else { return nil }
        }
        var current = Array(plain[lines])
        while let first = current.first, first.allSatisfy(\.isWhitespace) { current.removeFirst() }
        while let last = current.last, last.allSatisfy(\.isWhitespace) { current.removeLast() }
        guard current == bodyLines(expected) else { return nil }

        let noteLines = bodyLines(notes)
        if noteLines == current { return (text, lines) }
        let rendered: [String]
        if !noteLines.isEmpty {
            rendered = [""] + noteLines + [""]
        } else {
            rendered = lines.upperBound == all.count && lines.isEmpty ? [] : [""]
        }
        return splice(rendered, into: lines, of: all)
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
        let notes = ["## Notes", ""] + noteLines + [""]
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
    let notesRegion: Range<Int>?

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

        // Notes: after the placeholder (comment lines directly under the heading), up to the separator rule
        // (the last non-blank line before `## Synthesis`) or Synthesis or the end.
        if let notesIndex, let notesEnd {
            var start = notesIndex + 1
            var line = start
            while line < notesEnd, plain[line].allSatisfy(\.isWhitespace) { line += 1 }
            var sawComment = false
            while line < notesEnd {
                guard let close = Self.commentEnd(plain, at: line, before: notesEnd) else { break }
                line = close + 1
                start = line
                sawComment = true
            }
            if !sawComment { start = notesIndex + 1 }
            var end = notesEnd
            if notesEnd < count, let last = (start..<notesEnd).last(where: { !plain[$0].allSatisfy(\.isWhitespace) }),
               Self.isThematicBreak(plain[last]) {
                end = last
            }
            notesRegion = start..<max(start, end)
        } else {
            notesRegion = nil
        }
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
    /// heading or a rule; text from `start` to the first of them, and after a rule, is a part without a heading.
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
            } else if rules[line],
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

    /// The lines of `range` without HTML comment lines (see `commentEnd`), blank lines at either end left out,
    /// joined.
    func uncommented(_ range: Range<Int>) -> String {
        var kept: [String] = []
        var line = range.lowerBound
        while line < range.upperBound {
            if let close = Self.commentEnd(plain, at: line, before: range.upperBound) {
                line = close + 1
                continue
            }
            kept.append(plain[line])
            line += 1
        }
        while let first = kept.first, first.allSatisfy(\.isWhitespace) { kept.removeFirst() }
        while let last = kept.last, last.allSatisfy(\.isWhitespace) { kept.removeLast() }
        return kept.joined(separator: "\n")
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
