import Foundation

/// One `- [ ]` / `- [x]` line of a task list. `depth` is its nesting level
/// (0 for a top-level task), from its indent.
nonisolated struct MarkdownTask: Equatable, Sendable {
    let checked: Bool
    let text: String
    var depth: Int = 0
}

/// One item of a plain list: `- text`, `* text`, `+ text`, or `1. text` / `1) text`. `marker` is the
/// ordered item's number as written ("3.", "2)"), nil for a bullet. `depth` is its nesting level (0 at the
/// top), from its indent.
nonisolated struct MarkdownListItem: Equatable, Sendable {
    let marker: String?
    let text: String
    var depth: Int = 0

    /// A bullet, or a numbered item at 1 (`1.`, `1)`): the only items that may interrupt a paragraph.
    var startsAtOneOrIsBullet: Bool {
        guard let marker else { return true }
        return Int(marker.dropLast()) == 1
    }
}

/// A structural block of a markdown body: headings, task lists, plain lists, quotes,
/// prose paragraphs and fenced code. Inline markup (bold, links,
/// `[[wikilinks]]`) stays in the text and is rendered by `InlineMarkdownText`;
/// markup it can't render (math, a stray `**`) is rewritten first by
/// `InlineMarkupCleanup`.
nonisolated enum MarkdownBodyBlock: Equatable, Sendable {
    case prose(String)
    case code(language: String?, code: String)
    /// An ATX heading (`#` … `######`), level 1–6.
    case heading(level: Int, text: String)
    /// Consecutive task-list lines, in order.
    case tasks([MarkdownTask])
    /// Consecutive plain list items, bulleted or numbered, in order.
    case list([MarkdownListItem])
    /// Consecutive `>` lines, without their markers; paragraphs inside are
    /// separated by a blank line. A callout (`> [!note] Title`) carries its
    /// kind, lowercased, and its title (the kind, capitalised, when the line
    /// gives none). A plain quote has neither.
    case quote(kind: String?, title: String?, text: String)
    /// A pipe table: a line with a pipe, a delimiter row of the same width (`|---|:---:|`; outer pipes are
    /// optional, but without them it needs two cells, so `---` under a line with a pipe is a rule), then lines
    /// with a pipe until one without. Cells are trimmed and a `\|` is a literal `|`; a pipe in inline code
    /// still splits the cell, as on GitHub. Every row has as many cells as the header (a short row is padded
    /// with empty cells, extra cells are dropped). Alignment colons are accepted and ignored. A table is not
    /// read inside a list item, a quote or a code fence.
    case table(headers: [String], rows: [[String]])

    /// `## Status`, `### Done`: up to six `#`, then a space, then the text. An
    /// optional closing run of `#` needs a space before it, so `## C#` keeps its `#`.
    private static let headingRe = try! NSRegularExpression(pattern: #"^ {0,3}(#{1,6})[ \t]+(.+?)(?:[ \t]+#+)?[ \t]*$"#)
    /// `- [ ] text`, `* [x] text`, `1. [X] text`, at any indent.
    private static let taskRe = try! NSRegularExpression(
        pattern: #"^([ \t]*)(?:[-*+]|\d+[.)])[ \t]+\[([ xX])\][ \t]+(\S.*)$"#
    )
    /// `- text`, `* text`, `+ text`, `1. text`, `1) text`, at any indent. A task line is matched first.
    private static let listRe = try! NSRegularExpression(
        pattern: #"^([ \t]*)([-*+]|\d{1,9}[.)])[ \t]+(\S.*)$"#
    )
    /// A thematic break: three or more `-`, `*` or `_`, spaces between allowed (`---`, `- - -`). Not a list.
    private static let ruleRe = try! NSRegularExpression(pattern: #"^ {0,3}([-*_])(?:[ \t]*\1){2,}[ \t]*$"#)
    /// `> text`, up to three spaces in. Nested markers (`> > text`) are peeled too.
    private static let quoteRe = try! NSRegularExpression(pattern: #"^ {0,3}>"#)
    /// `[!warning]`, `[!note]+ Title`: the first line of a callout.
    private static let calloutRe = try! NSRegularExpression(pattern: #"^\[!([A-Za-z][\w-]*)\][+-]?[ \t]*(.*)$"#)

    static func blocks(from rawBody: String) -> [MarkdownBodyBlock] {
        let lines = rawBody.components(separatedBy: "\n")
        var blocks: [MarkdownBodyBlock] = []
        var proseBuffer: [String] = []
        var codeBuffer: [String] = []
        var taskBuffer: [MarkdownTask] = []
        var listBuffer: [MarkdownListItem] = []
        /// The line before was blank: an indented line then is not a continuation of the item above.
        var afterBlank = false
        /// The indent widths of the open items above, and whether each is numbered, through the list and task
        /// blocks of one run, so a task under a bullet (or a bullet under a task) keeps its nesting across the
        /// two blocks.
        var openIndents: [(indent: Int, numbered: Bool)] = []
        var quoteBuffer: [String] = []
        var codeLanguage: String?
        var inCode = false

        func flushProse() {
            let joined = proseBuffer.joined(separator: "\n")
            for para in paragraphs(in: joined) { blocks.append(.prose(InlineMarkupCleanup.clean(para))) }
            proseBuffer.removeAll(keepingCapacity: true)
        }
        func flushTasks() {
            if !taskBuffer.isEmpty { blocks.append(.tasks(taskBuffer)) }
            taskBuffer.removeAll(keepingCapacity: true)
        }
        func flushList() {
            if !listBuffer.isEmpty { blocks.append(.list(listBuffer)) }
            listBuffer.removeAll(keepingCapacity: true)
        }
        /// The run of lists and tasks is over: what comes next nests from the top again.
        func endListRun() {
            flushTasks()
            flushList()
            openIndents.removeAll(keepingCapacity: true)
        }
        /// An item's nesting level from its indent width: one under the nearest open item indented less, so a
        /// list indented by 2 spaces, 4 spaces or tabs nests one level per step, even when branches of the
        /// same list use different widths.
        func level(indent: Int, numbered: Bool = false) -> Int {
            while let last = openIndents.last, last.indent >= indent { openIndents.removeLast() }
            let level = openIndents.count
            openIndents.append((indent, numbered))
            return level
        }
        /// A numbered item not at 1 right under an item's text (no blank line between) goes on a numbered list
        /// open at its indent, or else it is more of that item's text, as CommonMark reads it: "2026. We wait"
        /// under a bullet does not start a list.
        func continuesTheItemAbove(_ item: MarkdownListItem) -> Bool {
            guard !(listBuffer.isEmpty && taskBuffer.isEmpty), !afterBlank, !item.startsAtOneOrIsBullet else {
                return false
            }
            return !openIndents.contains { $0.indent == item.depth && $0.numbered }
        }
        /// A paragraph is running: the last prose line is text, not blank.
        func paragraphRuns() -> Bool {
            proseBuffer.last.map { !$0.trimmingCharacters(in: .whitespaces).isEmpty } ?? false
        }
        func flushQuote() {
            if !quoteBuffer.isEmpty, let q = quote(from: quoteBuffer) { blocks.append(q) }
            quoteBuffer.removeAll(keepingCapacity: true)
        }

        /// The lines before this index were read as part of a table.
        var tableEnd = 0

        for (index, line) in lines.enumerated() {
            if index < tableEnd { continue }
            let trimmed = line.trimmingCharacters(in: .whitespaces)
            if trimmed.hasPrefix("```") {
                if inCode {
                    blocks.append(.code(language: codeLanguage, code: codeBuffer.joined(separator: "\n")))
                    codeBuffer.removeAll(keepingCapacity: true)
                    codeLanguage = nil
                    inCode = false
                } else {
                    flushQuote()
                    endListRun()
                    flushProse()
                    let lang = String(trimmed.dropFirst(3)).trimmingCharacters(in: .whitespaces)
                    codeLanguage = lang.isEmpty ? nil : lang
                    inCode = true
                }
                continue
            }
            if inCode { codeBuffer.append(line); continue }
            if let inner = quoteContent(of: line) {
                endListRun()
                flushProse()
                quoteBuffer.append(inner)
                continue
            }
            // A quote ends at the first line without a `>`, blank or not.
            flushQuote()
            // A table starts at a line with a pipe followed by a delimiter row (outer pipes optional). Right
            // under a list item (no blank line between) it is more of that item's text, as it was before
            // tables; under a task line it is a table, since a task has no continuation lines.
            if trimmed.contains("|"), afterBlank || listBuffer.isEmpty,
               listItem(in: line) == nil, heading(in: line) == nil,
               let (parsed, end) = parseTable(in: lines, at: index) {
                afterBlank = false
                endListRun()
                flushProse()
                blocks.append(parsed)
                tableEnd = end
                continue
            }
            if let task = task(in: line) {
                flushList()
                flushProse()
                taskBuffer.append(MarkdownTask(checked: task.checked, text: task.text, depth: level(indent: task.depth)))
                afterBlank = false
                continue
            }
            // Inside a running paragraph only a bullet or a list starting at 1 begins a list: a hard-wrapped
            // line that starts "2026. We" is more of the paragraph.
            // "2026. We wait" right under a task is more of the task's text, as under a bullet. (Any other
            // unindented line ends a task list: see `aBlankLineInsideAListKeepsItTogetherAndProseEndsIt`.)
            if let item = listItem(in: line), !taskBuffer.isEmpty, continuesTheItemAbove(item),
               let last = taskBuffer.last {
                taskBuffer[taskBuffer.count - 1] = MarkdownTask(
                    checked: last.checked, text: last.text + " " + InlineMarkupCleanup.clean(trimmed), depth: last.depth)
                continue
            }
            if let item = listItem(in: line), !paragraphRuns() || item.startsAtOneOrIsBullet,
               !continuesTheItemAbove(item) {
                flushTasks()
                flushProse()
                listBuffer.append(MarkdownListItem(marker: item.marker, text: item.text,
                                                   depth: level(indent: item.depth, numbered: item.marker != nil)))
                afterBlank = false
                continue
            }
            // A rule right under a list ends it and stands on its own, before whatever follows.
            if isRule(trimmed), !(taskBuffer.isEmpty && listBuffer.isEmpty), !afterBlank {
                endListRun()
                flushProse()
                blocks.append(.prose(trimmed))
                continue
            }
            // A blank line inside a list doesn't end it; anything else does, but a line right under an item,
            // indented or not (a lazy continuation), is more of that item's text: not a heading or a rule.
            if trimmed.isEmpty && !(taskBuffer.isEmpty && listBuffer.isEmpty) {
                afterBlank = true
                continue
            }
            if !listBuffer.isEmpty, !afterBlank, !isRule(trimmed), heading(in: line) == nil, let last = listBuffer.last {
                listBuffer[listBuffer.count - 1] = MarkdownListItem(
                    marker: last.marker, text: last.text + " " + InlineMarkupCleanup.clean(trimmed), depth: last.depth)
                continue
            }
            afterBlank = false
            endListRun()
            if let heading = heading(in: line) {
                flushProse()
                blocks.append(heading)
                continue
            }
            proseBuffer.append(line)
        }

        if inCode { blocks.append(.code(language: codeLanguage, code: codeBuffer.joined(separator: "\n"))) }
        flushQuote()
        endListRun()
        flushProse()
        return blocks
    }

    /// The leading blocks of `blocks` holding at most `budget` characters of
    /// text, cutting the last one short when it overflows. `truncated` is true
    /// when anything was left out.
    ///
    /// Clipping a view does not stop SwiftUI laying out what it hides: a card
    /// that clipped a 220 KB body still measured all of it. A view that shows
    /// a bounded excerpt renders this prefix instead, so its text layout is
    /// bounded by the budget, not the file. (`prefix` is one linear pass; split
    /// the body into blocks once per file read, not per render.)
    /// Kept for tests: its only view caller went with the per-file card in #812.
    static func prefix(_ blocks: [MarkdownBodyBlock], characters budget: Int)
        -> (blocks: [MarkdownBodyBlock], truncated: Bool) {
        var out: [MarkdownBodyBlock] = []
        var remaining = budget
        for block in blocks {
            let size = block.characterCount
            if size <= remaining {
                out.append(block)
                remaining -= size
                continue
            }
            if let cut = block.cut(to: remaining) { out.append(cut) }
            return (out, true)
        }
        return (out, false)
    }

    var characterCount: Int {
        switch self {
        case .prose(let t), .heading(_, let t): return t.count
        case .code(_, let c): return c.count
        case .tasks(let tasks): return tasks.reduce(0) { $0 + $1.text.count }
        case .list(let items): return items.reduce(0) { $0 + $1.text.count }
        case .quote(_, let title, let text): return (title?.count ?? 0) + text.count
        case .table(let headers, let rows):
            return headers.reduce(0) { $0 + $1.count } + rows.reduce(0) { $0 + $1.reduce(0) { $0 + $1.count } }
        }
    }

    /// This block shortened to at most `limit` characters, or nil if nothing
    /// meaningful fits.
    private func cut(to limit: Int) -> MarkdownBodyBlock? {
        guard limit > 0 else { return nil }
        switch self {
        case .prose(let t): return .prose(String(t.prefix(limit)) + "…")
        case .code(let lang, let c): return .code(language: lang, code: String(c.prefix(limit)))
        case .heading(let level, let t): return .heading(level: level, text: String(t.prefix(limit)))
        case .tasks(let tasks):
            var kept: [MarkdownTask] = []
            var used = 0
            for task in tasks {
                used += task.text.count
                if used > limit { break }
                kept.append(task)
            }
            return kept.isEmpty ? nil : .tasks(kept)
        case .list(let items):
            var kept: [MarkdownListItem] = []
            var used = 0
            for item in items {
                used += item.text.count
                if used > limit { break }
                kept.append(item)
            }
            return kept.isEmpty ? nil : .list(kept)
        case .quote(let kind, let title, let text):
            let room = limit - (title?.count ?? 0)
            guard room > 0 else { return nil }
            return .quote(kind: kind, title: title, text: String(text.prefix(room)) + "…")
        case .table(let headers, let rows):
            var kept: [[String]] = []
            var used = headers.reduce(0) { $0 + $1.count }
            guard used <= limit else { return nil }
            for row in rows {
                used += row.reduce(0) { $0 + $1.count }
                if used > limit { break }
                kept.append(row)
            }
            return .table(headers: headers, rows: kept)
        }
    }

    /// The cells of one table line: the outer pipes dropped, split on `|` with the daily-file parser's rule
    /// (`splitTableCells`: a pipe inside `[[note|alias]]` stays), `\|` a literal pipe, each cell trimmed.
    private static func tableCells(of line: String) -> [String] {
        var inner = line.trimmingCharacters(in: .whitespacesAndNewlines)
        if inner.hasPrefix("|") { inner.removeFirst() }
        if inner.hasSuffix("|"), !inner.hasSuffix("\\|") { inner.removeLast() }
        let escaped = "\u{1}"
        return splitTableCells(inner.replacingOccurrences(of: "\\|", with: escaped)).map {
            $0.replacingOccurrences(of: escaped, with: "|").trimmingCharacters(in: .whitespacesAndNewlines)
        }
    }

    /// `---`, `:---`, `:---:`, `---:`: one cell of a delimiter row.
    private static let delimiterCellRe = try! NSRegularExpression(pattern: #"^:?-+:?$"#)

    /// A line that continues a table: it has a pipe and is not a heading, a quote, a list or task item, a
    /// fence or a rule, each of which ends the table and keeps its own block type.
    private static func isTableRow(_ line: String) -> Bool {
        let trimmed = line.trimmingCharacters(in: .whitespacesAndNewlines)
        return trimmed.contains("|") && !trimmed.hasPrefix("```") && !isRule(trimmed)
            && quoteContent(of: line) == nil && heading(in: line) == nil
            && task(in: line) == nil && listItem(in: line) == nil
    }

    /// The table starting at `lines[start]` and the index of the first line after it, or nil when the next
    /// line is not a delimiter row of the header's width (the `|` line is then prose).
    private static func parseTable(in lines: [String], at start: Int) -> (MarkdownBodyBlock, Int)? {
        guard start + 1 < lines.count else { return nil }
        let headers = tableCells(of: lines[start])
        let delimiter = lines[start + 1].trimmingCharacters(in: .whitespacesAndNewlines)
        let marks = tableCells(of: delimiter)
        // The delimiter row has the header's cell count, and either outer pipes or two cells: `---` under a
        // line with a pipe is a rule, not a one-column table.
        guard marks.count == headers.count, delimiter.hasPrefix("|") || marks.count >= 2,
              marks.allSatisfy({ delimiterCellRe.firstMatch(in: $0, range: NSRange(location: 0, length: ($0 as NSString).length)) != nil })
        else { return nil }
        var rows: [[String]] = []
        var end = start + 2
        while end < lines.count, isTableRow(lines[end]) {
            var cells = tableCells(of: lines[end])
            if cells.count > headers.count { cells.removeLast(cells.count - headers.count) }
            while cells.count < headers.count { cells.append("") }
            rows.append(cells.map(InlineMarkupCleanup.clean))
            end += 1
        }
        return (.table(headers: headers.map(InlineMarkupCleanup.clean), rows: rows), end)
    }

    private static func heading(in line: String) -> MarkdownBodyBlock? {
        let ns = line as NSString
        guard let m = headingRe.firstMatch(in: line, range: NSRange(location: 0, length: ns.length)) else {
            return nil
        }
        return .heading(level: m.range(at: 1).length,
                        text: InlineMarkupCleanup.clean(ns.substring(with: m.range(at: 2))))
    }

    private static func task(in line: String) -> MarkdownTask? {
        let ns = line as NSString
        guard let m = taskRe.firstMatch(in: line, range: NSRange(location: 0, length: ns.length)) else {
            return nil
        }
        // `depth` holds the indent width (a tab counts 4) until `blocks` ranks it.
        let indent = ns.substring(with: m.range(at: 1)).reduce(0) { $0 + ($1 == "\t" ? 4 : 1) }
        let text = InlineMarkupCleanup.clean(ns.substring(with: m.range(at: 3)).trimmingCharacters(in: .whitespaces))
        return MarkdownTask(checked: ns.substring(with: m.range(at: 2)) != " ", text: text, depth: indent)
    }

    private static func isRule(_ text: String) -> Bool {
        ruleRe.firstMatch(in: text, range: NSRange(location: 0, length: (text as NSString).length)) != nil
    }

    private static func listItem(in line: String) -> MarkdownListItem? {
        let ns = line as NSString
        let whole = NSRange(location: 0, length: ns.length)
        guard ruleRe.firstMatch(in: line, range: whole) == nil,
              let m = listRe.firstMatch(in: line, range: whole) else { return nil }
        // `depth` holds the indent width (a tab counts 4) until `blocks` ranks it.
        let indent = ns.substring(with: m.range(at: 1)).reduce(0) { $0 + ($1 == "\t" ? 4 : 1) }
        let marker = ns.substring(with: m.range(at: 2))
        let raw = ns.substring(with: m.range(at: 3)).trimmingCharacters(in: .whitespaces)
        // An empty task box (`- [ ]` with no text) is not an item: it stays the text it is.
        if raw == "[ ]" || raw.lowercased() == "[x]" { return nil }
        let text = InlineMarkupCleanup.clean(raw)
        return MarkdownListItem(marker: marker.first?.isNumber == true ? marker : nil, text: text, depth: indent)
    }

    /// The text of a `>` line with every leading marker (and the one space
    /// after each) removed, or nil when the line isn't a quote line.
    private static func quoteContent(of line: String) -> String? {
        var rest = Substring(line)
        guard quoteRe.firstMatch(in: line, range: NSRange(location: 0, length: (line as NSString).length)) != nil else {
            return nil
        }
        while true {
            let trimmed = rest.drop(while: { $0 == " " })
            guard trimmed.first == ">" else { break }
            rest = trimmed.dropFirst()
            if rest.first == " " { rest = rest.dropFirst() }
        }
        return String(rest)
    }

    /// One quote block from its lines (markers already removed). A callout's
    /// first line gives its kind and title; blank lines separate paragraphs.
    private static func quote(from lines: [String]) -> MarkdownBodyBlock? {
        var lines = lines
        var kind: String?
        var title: String?
        if let first = lines.first {
            let ns = first as NSString
            if let m = calloutRe.firstMatch(in: first, range: NSRange(location: 0, length: ns.length)) {
                let k = ns.substring(with: m.range(at: 1)).lowercased()
                let t = ns.substring(with: m.range(at: 2)).trimmingCharacters(in: .whitespaces)
                kind = k
                title = InlineMarkupCleanup.clean(t.isEmpty ? k.prefix(1).uppercased() + k.dropFirst() : t)
                lines.removeFirst()
            }
        }
        let text = paragraphs(in: lines.joined(separator: "\n"))
            .map(InlineMarkupCleanup.clean)
            .joined(separator: "\n\n")
        if text.isEmpty && title == nil { return nil }
        return .quote(kind: kind, title: title, text: text)
    }

    private static func paragraphs(in text: String) -> [String] {
        text.components(separatedBy: "\n")
            .reduce(into: [[String]]()) { acc, line in
                if line.trimmingCharacters(in: .whitespaces).isEmpty {
                    if acc.last?.isEmpty == false { acc.append([]) }
                } else {
                    if acc.isEmpty { acc.append([]) }
                    acc[acc.count - 1].append(line)
                }
            }
            .map { $0.joined(separator: "\n").trimmingCharacters(in: .whitespacesAndNewlines) }
            .filter { !$0.isEmpty }
    }
}
