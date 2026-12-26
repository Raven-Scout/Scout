import Foundation

/// One hit of the page's search box.
nonisolated struct KBSearchHit: Identifiable, Equatable {
    /// Why the note matched.
    enum Match: Equatable {
        /// Its name, ranked by `KBSearch.nameRank` (0 is best).
        case name(rank: Int)
        /// Its text, this many times.
        case text(count: Int)
    }

    let path: String
    let name: String
    /// The note's first paragraph; the first matching line when it has none.
    let snippet: String
    var match: Match = .text(count: 1)
    /// One of Scout's own records: in the tree's "Scout's records" group.
    var isRecord: Bool = false
    var id: String { path }

    /// Where a note lives, in words: its folders joined by " › ", without the
    /// knowledge-base folder every note shares or the file name. "" at the top.
    static func place(_ path: String) -> String {
        var folders = path.split(separator: "/").dropLast().map(String.init)
        if folders.first == "knowledge-base" { folders.removeFirst() }
        return folders.map { $0.replacingOccurrences(of: "-", with: " ") }.joined(separator: " › ")
    }
}

/// What a search found: the owner's own notes, then Scout's records, each
/// ranked. Records never come before a note of the owner's.
nonisolated struct KBSearchResults: Equatable {
    let query: String
    let notes: [KBSearchHit]
    let records: [KBSearchHit]

    static let empty = KBSearchResults(query: "", notes: [], records: [])

    /// Every hit in the order shown.
    var all: [KBSearchHit] { notes + records }
    var isEmpty: Bool { notes.isEmpty && records.isEmpty }

    /// The heading over Scout's records in the list.
    static let recordsHeading = "In Scout's records"

    /// The one sentence over the list, or nil when the hits speak for
    /// themselves.
    var message: String? {
        let q = query.trimmingCharacters(in: .whitespaces)
        guard KBSearch.isSearchable(q) else { return "Type two letters or more to search." }
        if isEmpty { return "No note's name or text has \u{201C}\(q)\u{201D}." }
        if notes.isEmpty { return "None of your notes has \u{201C}\(q)\u{201D}. Some of Scout's own records do." }
        return nil
    }
}

/// The search box's rules. Pure, so tests pin them.
///
/// Notes whose name matches come first, ranked the way the map's old "Find
/// a note" box ranked them (whole name, then start of the name, then start
/// of a word in it, then anywhere in it, then anywhere in its path; ties go
/// to the note with more links). Then notes whose text matches, most
/// matches first. Scout's own records (logs, audits, queues) follow all of
/// the owner's notes, in the same order. There is no cap: the old box
/// stopped at 30 hits in folder order, so a common word filled up with
/// records before it reached a project.
nonisolated enum KBSearch {
    static func isSearchable(_ query: String) -> Bool { query.trimmingCharacters(in: .whitespaces).count >= 2 }

    /// How well a note's name matches `term` (lowercased): 0 the whole
    /// name, 1 its start, 2 the start of a word in it, 3 anywhere in it,
    /// 4 anywhere in the folders it sits in; nil for no match. The path's
    /// first folder (the knowledge base itself) isn't counted: every note
    /// would match it.
    static func nameRank(name: String, path: String, term: String) -> Int? {
        let l = name.lowercased()
        if l == term { return 0 }
        if l.hasPrefix(term) { return 1 }
        let words = l.split(whereSeparator: { " -_/·:.".contains($0) })
        if words.contains(where: { $0.hasPrefix(term) }) { return 2 }
        if l.contains(term) { return 3 }
        let folders = path.lowercased().split(separator: "/").dropFirst().dropLast()
        if folders.contains(where: { $0.contains(term) }) { return 4 }
        return nil
    }

    /// Times `term` (lowercased) appears in `text`, case ignored.
    static func occurrences(of term: String, in text: String) -> Int {
        guard !term.isEmpty else { return 0 }
        var count = 0
        var range = text.startIndex..<text.endIndex
        while let hit = text.range(of: term, options: [.caseInsensitive], range: range) {
            count += 1
            range = hit.upperBound..<text.endIndex
        }
        return count
    }

    /// How much of a note the summary reads: its first paragraph is near
    /// the top, and a note can run to a megabyte.
    static let summaryPrefix = 16_000

    static func search(_ query: String, tree: [KBNode], index: KBIndex) -> KBSearchResults {
        let trimmed = query.trimmingCharacters(in: .whitespaces)
        guard isSearchable(trimmed) else { return KBSearchResults(query: query, notes: [], records: []) }
        let term = trimmed.lowercased()
        // A query that is exactly a tag (typed, or from a chip) matches the
        // tag where it occurs, not letters inside a longer one, and not names.
        let tag = KBTag.normalized(trimmed)

        var degree: [String: Int] = [:]
        for e in index.edges { degree[e.from, default: 0] += 1; degree[e.to, default: 0] += 1 }
        let records = recordPaths(in: tree)

        var hits: [KBSearchHit] = []
        for file in tree.flatMap(\.allFiles) where file.ext == "md" {
            let text = index.textByFile[file.relativePath]
            let rank = tag == nil ? nameRank(name: file.displayName, path: file.relativePath, term: term) : nil
            var match: KBSearchHit.Match?
            var line: String?
            if let rank {
                match = .name(rank: rank)
            } else if let text {
                if let tag {
                    let lines = text.components(separatedBy: "\n").filter { KBTag.tags(in: $0).contains(tag) }
                    if !lines.isEmpty {
                        match = .text(count: lines.count)
                        line = lines.first
                    }
                } else {
                    let count = occurrences(of: term, in: text)
                    if count > 0 {
                        match = .text(count: count)
                        line = text.components(separatedBy: "\n").first { $0.lowercased().contains(term) }
                    }
                }
            }
            guard let match else { continue }
            let summary = text.map { KnowledgeBaseService.summary(of: String($0.prefix(summaryPrefix))) } ?? ""
            let snippet = summary.isEmpty
                ? (line ?? "").trimmingCharacters(in: .whitespaces).prefix(120).description
                : summary
            hits.append(KBSearchHit(path: file.relativePath, name: file.displayName, snippet: snippet,
                                    match: match, isRecord: records.contains(file.relativePath)))
        }
        let ranked = rank(hits, degree: degree)
        return KBSearchResults(query: query, notes: ranked.filter { !$0.isRecord },
                               records: ranked.filter(\.isRecord))
    }

    /// The notes the tree files under "Scout's records" (`KBTreeGrouping`).
    /// A tree with none of the owner's folders draws no such group, so
    /// nothing in it counts as a record.
    static func recordPaths(in tree: [KBNode]) -> Set<String> {
        guard let group = KBTreeGrouping.grouped(tree).first(where: KBTreeGrouping.isRecordsGroup) else { return [] }
        return Set(group.allFiles.map(\.relativePath))
    }

    /// Name hits by rank, then by links; then text hits by count; ties by name.
    static func rank(_ hits: [KBSearchHit], degree: [String: Int] = [:]) -> [KBSearchHit] {
        func key(_ h: KBSearchHit) -> (Int, Int, Int) {
            switch h.match {
            case .name(let rank): return (0, rank, -(degree[h.path] ?? 0))
            case .text(let count): return (1, -count, 0)
            }
        }
        return hits.sorted { a, b in
            let (ka, kb) = (key(a), key(b))
            if ka != kb { return ka < kb }
            let byName = a.name.localizedCaseInsensitiveCompare(b.name)
            return byName != .orderedSame ? byName == .orderedAscending : a.path < b.path
        }
    }
}
