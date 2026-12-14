import Combine
import Foundation
import SwiftUI

/// Builds and maintains the knowledge-base file tree under
/// `~/Scout/knowledge-base/`, keeping it in sync via FSEvents.
///
/// Loads on the page's first appearance and reparses (debounced) on file
/// events, producing a recursive `KBNode` tree rather than a flat item list,
/// since the KB is an arbitrarily-nested folder of `.md`/`.yaml` notes the
/// user browses and edits in place. It also holds what the page was showing
/// (the open note, the open folders), so leaving the page and coming back
/// lands where the reader left it.
@MainActor
final class KnowledgeBaseService: ObservableObject {
    enum State: Equatable {
        case idle, loading, loaded
        case missing(URL)
        case failed(String)
    }

    @Published private(set) var tree: [KBNode] = [] { didSet { generation &+= 1 } }
    @Published private(set) var state: State = .idle
    /// Wikilink graph index, rebuilt on every reparse. Powers backlinks,
    /// in-app wikilink navigation and the local graph.
    @Published private(set) var index: KBIndex = .empty { didSet { generation &+= 1 } }

    /// Bumped whenever `tree` or `index` is replaced; keys per-reparse caches.
    private var generation = 0
    /// Changes whenever `tree` or `index` is replaced — a cheap key for views
    /// that rebuild something from the whole index (the web map).
    var indexGeneration: Int { generation }
    private var networkStatsCache: (generation: Int, hubCap: Int, stats: KBNetworkStats)?

    /// The scout directory; the KB lives in its `knowledge-base/` subfolder.
    let scoutDirectory: URL
    /// Root scanned for the tree: `scoutDirectory/knowledge-base`.
    let kbDirectory: URL

    /// The note open on the page (its path relative to the Scout folder),
    /// or nil for the overview. Kept here, not in the view: the view is
    /// rebuilt every time the page is picked.
    @Published var selectedPath: String? = nil
    /// The rows open in the tree: folders, and the records group
    /// (`KBTreeGrouping`). Kept here for the same reason.
    @Published var expanded: Set<String> = []

    /// What the page shows when no note is open.
    enum OverviewPane: String, Sendable {
        /// What Scout wrote lately: where the page opens.
        case changes
        /// The map of every note. Its web page is made when this is picked.
        case map
        /// The report on unlinked and broken notes.
        case health
    }
    /// Kept here so going from the map to a note and back returns to the
    /// map. The page sets it back to `.changes` each time it is picked
    /// (`pageOpened()`), so the map is never the first thing drawn.
    @Published var overviewPane: OverviewPane = .changes

    /// The page was picked: with no note open it starts on what changed.
    func pageOpened() {
        if overviewPane != .changes { overviewPane = .changes }
    }

    /// The tree as the page draws it: the knowledge folders first, the rest
    /// in one closed group.
    var browseTree: [KBNode] { KBTreeGrouping.grouped(tree, spaces: spaces, v2: isV2) }

    /// The vault's spaces as found on disk by the last scan (`VaultLayout.spaces(of:)`); empty on layout v1.
    /// Set before `tree`, so whatever redraws for a new tree groups it by the spaces of the same scan.
    private(set) var spaces: Set<String> = []
    /// Whether the last scan found layout v2 (`VaultLayout.version(of:)`), spaces or not.
    private(set) var isV2 = false

    /// Open a note: select it and open every row that holds it, so a note
    /// reached by a link or a search inside the closed group is on screen.
    func open(_ path: String) {
        let rows = KBTreeGrouping.rowsToOpen(for: path, in: tree, spaces: spaces, v2: isV2)
        if !expanded.isSuperset(of: rows) { expanded.formUnion(rows) }
        selectedPath = path
    }

    private let fileEvents: any FileSystemEventSource
    private var watchTask: Task<Void, Never>?
    /// Whether file events are arriving: set when a watch starts, cleared
    /// when its stream ends (the source couldn't watch the folder).
    private(set) var isWatching = false
    /// Tells a watch that ended from one that was replaced.
    private var watchID = 0
    /// The scan in flight. It is never cancelled for a newer one: a scan
    /// asked for meanwhile runs when this one has delivered (`rescanWanted`).
    private var scanTask: Task<Void, Never>?
    private var rescanWanted = false
    /// The short wait between a file event and the scan it asks for.
    private var scanTimer: Task<Void, Never>?
    /// Scans started since launch (tests check a return to the page starts none).
    private(set) var scansStarted = 0

    /// Directory entries never surfaced in the tree. `nonisolated`: read by the
    /// detached tree build in `buildChildren`.
    private nonisolated static let ignoredNames: Set<String> = [
        ".git", ".obsidian", ".scout-cache", ".scout-logs", ".scout-state",
        "node_modules", ".DS_Store",
    ]
    /// File extensions the tree shows (and the editor can open). `nonisolated`:
    /// read by the detached tree build in `buildChildren`.
    private nonisolated static let visibleExtensions: Set<String> = ["md", "yaml", "yml"]

    /// Unsaved editor drafts, kept across navigation (see `KBDraftStore`).
    let drafts: KBDraftStore

    init(scoutDirectory: URL, fileEvents: any FileSystemEventSource, drafts: KBDraftStore? = nil) {
        self.drafts = drafts ?? .shared
        // `contentsOfDirectory(at:)` returns symlink-resolved file URLs, so
        // resolve the root too. Otherwise, when ~/Scout is a symlink, the tree's
        // node URLs (real path) and this root (symlink path) mismatch — breaking
        // relative-path stripping and the writer's in-KB guard ("people.md is
        // outside the knowledge base").
        let resolved = scoutDirectory.resolvingSymlinksInPath()
        self.scoutDirectory = resolved
        self.kbDirectory = resolved.appendingPathComponent(VaultLayout.knowledgeBase)
        self.fileEvents = fileEvents
        self.drafts.protectLab(of: resolved)
    }

    /// Answers of `isLabPage`, by path; emptied on every reparse.
    private var labPageCache: [String: Bool] = [:]

    /// Whether `url` is a Lab page, read-only in the Knowledge Base: the
    /// writer's own test (`KBLabPages.contains(_:scoutDirectory:)`), so what
    /// the editor shows editable is what saves. Cached until the next reparse.
    func isLabPage(_ url: URL) -> Bool {
        let key = url.standardizedFileURL.path
        if let known = labPageCache[key] { return known }
        let answer = KBLabPages.contains(url, scoutDirectory: scoutDirectory)
        labPageCache[key] = answer
        return answer
    }

    /// `isLabPage` for a path relative to the Scout folder.
    func isLabPage(relativePath: String) -> Bool {
        isLabPage(scoutDirectory.appendingPathComponent(relativePath))
    }

    /// Whether showing the page has to read the knowledge base. Not when
    /// the tree is in memory and the watcher is keeping it current, and not
    /// while the first scan is still on its way. A watcher that isn't
    /// running may have missed changes, and a folder that was missing or
    /// unreadable is worth another look.
    nonisolated static func needsScanOnLoad(state: State, isWatching: Bool, scanInFlight: Bool) -> Bool {
        guard isWatching else { return true }
        switch state {
        case .loaded: return false
        case .idle, .loading: return !scanInFlight
        case .missing, .failed: return true
        }
    }

    /// Build the tree and start watching. Called every time the page
    /// appears; a return to a tree that is loaded and watched does nothing.
    func load() {
        guard Self.needsScanOnLoad(state: state, isWatching: isWatching,
                                   scanInFlight: scanTask != nil) else { return }
        state = .loading
        reparse()
        startWatching()
    }

    /// Re-scan immediately — called by the view after a write (create/delete/
    /// rename) so the tree reflects the change without waiting on FSEvents.
    func reload() { reparse() }

    /// Read a file's full text contents, or nil if unreadable.
    func readFile(_ url: URL) -> String? {
        try? String(contentsOf: url, encoding: .utf8)
    }

    /// Scan again and wait for it — used by tests (and anyone who needs the
    /// tree/index to reflect disk right now). With a scan already running,
    /// this waits for that one and the one queued behind it.
    func reparseAndWait() async {
        reparse()
        await scanTask?.value
    }

    /// Wait for the scan in flight, if any, without asking for another.
    func scanSettled() async {
        await scanTask?.value
    }

    // MARK: - Tree building

    private nonisolated enum ReparseOutcome {
        case missing
        case failed(String)
        case loaded([KBNode], KBIndex, KBNetworkStats, spaces: Set<String>, v2: Bool)
    }

    /// Rebuild tree + index. The directory walk and the per-note reads run off
    /// the main actor (a few hundred notes means hundreds of disk reads — doing
    /// that on the main actor on every FSEvent froze the UI, same class of
    /// problem as the activity-heatmap fix); only publishing hops back to main.
    ///
    /// A scan in flight is left to finish: cancelling it for each new request
    /// threw its work away, and with notes being written faster than a scan
    /// takes, none ever delivered. A request made meanwhile runs one more
    /// scan when this one lands, however many requests there were.
    private func reparse() {
        guard scanTask == nil else { rescanWanted = true; return }
        let kbDir = kbDirectory
        let scoutDir = scoutDirectory
        scansStarted += 1
        scanTask = Task { [weak self] in
            while true {
                let result = await Task.detached(priority: .userInitiated) {
                    KnowledgeBaseService.scan(kbDirectory: kbDir, scoutDirectory: scoutDir)
                }.value
                guard let self else { return }
                self.apply(result, kbDirectory: kbDir)
                // No suspension between here and clearing `scanTask`, so a
                // request can't slip in unseen.
                if self.rescanWanted {
                    self.rescanWanted = false
                    self.scansStarted += 1
                    continue
                }
                self.scanTask = nil
                return
            }
        }
    }

    private nonisolated static func scan(kbDirectory kbDir: URL, scoutDirectory scoutDir: URL) -> ReparseOutcome {
        var isDir: ObjCBool = false
        guard FileManager.default.fileExists(atPath: kbDir.path, isDirectory: &isDir),
              isDir.boolValue else { return .missing }
        // Distinguish "directory exists but can't be read" (permissions,
        // sandbox) from a genuinely empty knowledge base.
        do { _ = try FileManager.default.contentsOfDirectory(atPath: kbDir.path) }
        catch { return .failed(error.localizedDescription) }
        let tree = buildChildren(of: kbDir, scoutDirectory: scoutDir)
        let index = buildIndex(tree: tree, scoutDirectory: scoutDir)
        let stats = computeNetworkStats(tree: tree, index: index, hubCap: defaultHubCap)
        return .loaded(tree, index, stats, spaces: VaultLayout.spaces(of: scoutDir),
                       v2: VaultLayout.version(of: scoutDir) == 2)
    }

    private func apply(_ result: ReparseOutcome, kbDirectory kbDir: URL) {
        // A symlink may point somewhere else now.
        labPageCache = [:]
        switch result {
        case .loaded(let tree, let index, let stats, let spaces, let v2):
            self.spaces = spaces
            isV2 = v2
            self.tree = tree
            self.index = index
            // Seed the cache after both bumps, so the overview's first
            // read after a reparse is a lookup, not a main-actor pass.
            networkStatsCache = (generation, Self.defaultHubCap, stats)
            state = .loaded
        case .missing:
            spaces = []
            isV2 = false
            tree = []
            index = .empty
            state = .missing(kbDir)
        case .failed(let message):
            spaces = []
            isV2 = false
            tree = []
            index = .empty
            state = .failed(message)
        }
    }

    /// Recursively build the sorted child nodes of `directory`. Directories sort
    /// before files; both alphabetically (case-insensitive). Empty directories
    /// (no visible descendants) are pruned so the tree stays readable.
    nonisolated static func buildChildren(of directory: URL, scoutDirectory: URL) -> [KBNode] {
        let fm = FileManager.default
        guard let entries = try? fm.contentsOfDirectory(
            at: directory,
            includingPropertiesForKeys: [.isDirectoryKey],
            options: [.skipsHiddenFiles]
        ) else { return [] }

        var dirs: [KBNode] = []
        var files: [KBNode] = []

        for url in entries {
            let name = url.lastPathComponent
            if ignoredNames.contains(name) { continue }

            let isDirectory = (try? url.resourceValues(forKeys: [.isDirectoryKey]))?.isDirectory ?? false
            let rel = relativePath(of: url, in: scoutDirectory)

            if isDirectory {
                let children = buildChildren(of: url, scoutDirectory: scoutDirectory)
                guard !children.isEmpty else { continue } // prune empties
                dirs.append(KBNode(kind: .directory, url: url, relativePath: rel,
                                   name: name, ext: "", children: children))
            } else {
                let ext = url.pathExtension.lowercased()
                guard visibleExtensions.contains(ext) else { continue }
                files.append(KBNode(kind: .file, url: url, relativePath: rel,
                                    name: name, ext: ext, children: []))
            }
        }

        let byName: (KBNode, KBNode) -> Bool = {
            $0.name.localizedCaseInsensitiveCompare($1.name) == .orderedAscending
        }
        return dirs.sorted(by: byName) + files.sorted(by: byName)
    }

    /// Path of `url` relative to `scoutDirectory`, or the last component if it
    /// somehow lies outside (shouldn't happen for KB files).
    nonisolated static func relativePath(of url: URL, in scoutDirectory: URL) -> String {
        let full = url.standardizedFileURL.path
        let prefix = scoutDirectory.standardizedFileURL.path + "/"
        return full.hasPrefix(prefix) ? String(full.dropFirst(prefix.count)) : url.lastPathComponent
    }

    /// Lowercased names of every non-hidden file under `scoutDirectory`
    /// (`.md` by stem, others by full name), skipping `ignoredNames` and the
    /// KB's own markdown notes — those are the resolver's job, and listing
    /// them would hide every resolver miss whose stem exists in the KB.
    /// Filenames only — no file is read. Refreshed on KB reparses only, so a
    /// vault file added outside the KB shows up after the next KB change.
    nonisolated static func vaultFileNames(under scoutDirectory: URL,
                                           skippingMarkdownIn kbDirectory: URL) -> Set<String> {
        guard let walker = FileManager.default.enumerator(
            at: scoutDirectory, includingPropertiesForKeys: [.isRegularFileKey],
            options: [.skipsHiddenFiles, .skipsPackageDescendants]) else { return [] }
        let kbPrefix = kbDirectory.standardizedFileURL.path + "/"
        var names = Set<String>()
        while let url = walker.nextObject() as? URL {
            if ignoredNames.contains(url.lastPathComponent) { walker.skipDescendants(); continue }
            guard (try? url.resourceValues(forKeys: [.isRegularFileKey]))?.isRegularFile == true else { continue }
            let isMarkdown = url.pathExtension.lowercased() == "md"
            if isMarkdown && url.standardizedFileURL.path.hasPrefix(kbPrefix) { continue }
            let name = url.lastPathComponent.lowercased()
            names.insert(isMarkdown ? (name as NSString).deletingPathExtension : name)
        }
        return names
    }

    // MARK: - Graph index

    /// Build the wikilink index from the current tree: a stem→path map, each
    /// file's outgoing link targets, and the note text itself. Reads every note
    /// exactly once (off the main actor, via `reparse`); the cached text serves
    /// backlink excerpts and full-text search without further disk I/O.
    nonisolated static func buildIndex(tree: [KBNode], scoutDirectory: URL) -> KBIndex {
        let files = tree.flatMap(\.allFiles).filter { $0.ext == "md" }
        var stemPaths: [String: [String]] = [:]
        var outByFile: [String: [String]] = [:]
        var textByFile: [String: String] = [:]
        for file in files {
            stemPaths[file.displayName.lowercased(), default: []].append(file.relativePath)
        }
        var typeByFile: [String: String] = [:]
        for file in files {
            guard let text = try? String(contentsOf: file.url, encoding: .utf8) else { continue }
            textByFile[file.relativePath] = text
            outByFile[file.relativePath] = extractWikilinks(text)
            typeByFile[file.relativePath] = frontmatterType(text)
        }
        return KBIndex(stemPaths: stemPaths, outByFile: outByFile,
                       textByFile: textByFile, typeByFile: typeByFile,
                       vaultNames: vaultFileNames(under: scoutDirectory,
                                                  skippingMarkdownIn: scoutDirectory.appendingPathComponent(VaultLayout.knowledgeBase)))
    }

    /// The `type:` value from a note's leading YAML frontmatter (lowercased),
    /// or nil. This is the ontology entity type the plugin writes — the
    /// authoritative signal for graph grouping, ahead of path heuristics.
    nonisolated static func frontmatterType(_ text: String) -> String? {
        let lines = text.components(separatedBy: "\n")
        guard lines.first?.trimmingCharacters(in: .whitespaces) == "---" else { return nil }
        for line in lines.dropFirst() {
            let t = line.trimmingCharacters(in: .whitespaces)
            if t == "---" { break }
            if t.hasPrefix("type:") {
                let value = t.dropFirst("type:".count).trimmingCharacters(in: .whitespaces).lowercased()
                return value.isEmpty ? nil : value
            }
        }
        return nil
    }

    /// Extract `[[target]]` / `[[target|alias]]` link targets (the part before
    /// `|`), de-duplicated, preserving original case and first-seen order.
    /// The alias separator may be escaped as `\|` — the form the KB writes
    /// inside table cells so the pipe isn't taken as a column break. What
    /// counts is `Wikilink`'s rule, the one `InlineMarkdownText` renders as
    /// links, so every link and backlink counted here shows as one.
    nonisolated static func extractWikilinks(_ text: String) -> [String] {
        var seen = Set<String>()
        var result: [String] = []
        for m in Wikilink.matches(in: text) {
            let raw = m.target.trimmingCharacters(in: .whitespaces)
            if !raw.isEmpty, seen.insert(raw.lowercased()).inserted { result.append(raw) }
        }
        return result
    }

    /// Resolve a wikilink target (e.g. `atlas`, `people/atlas`, `atlas#Notes`,
    /// possibly with spaces) to a repo-relative path, or nil if no matching
    /// note exists. See `KBIndex.resolve(_:from:)`.
    func resolveWikilink(_ target: String) -> String? {
        index.resolve(target)
    }

    /// Outgoing links of a note, each with its resolved target (nil = no note;
    /// see `networkStats()` for which of those count as dangling).
    func outgoingLinks(for relPath: String) -> [KBLink] {
        let targets = index.outByFile[relPath] ?? []
        let resolved = index.resolvedOut[relPath] ?? []
        return zip(targets, resolved).map { KBLink(target: $0, resolved: $1) }
    }

    /// Notes that link to `relPath`, with a one-line excerpt around the link.
    /// Serves everything from the index — no disk reads.
    func backlinks(for relPath: String) -> [KBBacklink] {
        var results: [KBBacklink] = []
        for (from, resolved) in index.resolvedOut where from != relPath && resolved.contains(relPath) {
            let excerpt = excerpt(in: index.textByFile[from] ?? "", from: from, linkingTo: relPath)
            results.append(KBBacklink(path: from,
                                      name: KBNode.displayName(forPath: from),
                                      excerpt: excerpt))
        }
        return results.sorted { $0.name.localizedCaseInsensitiveCompare($1.name) == .orderedAscending }
    }

    /// A short plain-text summary of a note for the map's side card: its first
    /// paragraph of prose (frontmatter, headings, the `**Last updated:**`
    /// header, tables, code and Scout comments skipped), markdown stripped.
    func summary(for relPath: String, maxLength: Int = 320) -> String {
        Self.summary(of: index.textByFile[relPath] ?? "", maxLength: maxLength)
    }

    nonisolated static func summary(of text: String, maxLength: Int = 320) -> String {
        let segments = KBDocSegment.segments(from: text)
        guard let para = segments.first(where: { seg in
            seg.kind == .paragraph && !KBDocSegment.isMetadata(seg)
                && seg.raw.trimmingCharacters(in: .whitespaces).count > 20
        }) ?? segments.first(where: { $0.kind == .list }) else { return "" }
        var s = para.raw.components(separatedBy: "\n")
            .filter { !ScoutMarker.isMarkerLine($0) }
            .joined(separator: " ")
        // [[target|alias]] → alias, [[target]] → target, [text](url) → text.
        s = s.replacingOccurrences(of: #"\[\[[^\]|]+?\\?\|([^\]]+)\]\]"#, with: "$1", options: .regularExpression)
            .replacingOccurrences(of: #"\[\[([^\]]+)\]\]"#, with: "$1", options: .regularExpression)
            .replacingOccurrences(of: #"\[([^\]]*)\]\([^)]*\)"#, with: "$1", options: .regularExpression)
            .replacingOccurrences(of: #"[*_`]+"#, with: "", options: .regularExpression)
            .replacingOccurrences(of: #"^\s*(?:[-*+]|\d+[.)])\s+"#, with: "", options: .regularExpression)
            .replacingOccurrences(of: #"\s+"#, with: " ", options: .regularExpression)
            .trimmingCharacters(in: .whitespaces)
        if s.count > maxLength { s = String(s.prefix(maxLength - 1)).trimmingCharacters(in: .whitespaces) + "…" }
        return s
    }

    /// The first line of `text` holding a wikilink that resolves to `target`,
    /// trimmed to 140 characters — exact, so a URL or a same-named note's
    /// link elsewhere in the note can't be picked instead.
    private func excerpt(in text: String, from source: String, linkingTo target: String) -> String {
        let line = text.components(separatedBy: "\n").first { line in
            line.contains("[[") && Self.extractWikilinks(line).contains { index.resolve($0, from: source) == target }
        }
        return (line ?? "").trimmingCharacters(in: .whitespaces).prefix(140).description
    }

    /// Unique undirected wikilink edges across the whole KB, precomputed off
    /// the main actor when the index is built.
    private func undirectedEdges() -> Set<KBGraphEdge> {
        index.edges
    }

    /// Undirected adjacency over `edges`. Shared by `localGraph(around:)` and
    /// `networkStats()` so "degree" means the same thing in both.
    nonisolated static func adjacency(of edges: Set<KBGraphEdge>) -> [String: Set<String>] {
        var adj: [String: Set<String>] = [:]
        for e in edges {
            adj[e.from, default: []].insert(e.to)
            adj[e.to, default: []].insert(e.from)
        }
        return adj
    }

    /// Build the local subgraph centred on `relPath`: BFS over undirected
    /// wikilink edges out to `depth` hops, capped at `maxNodes` by degree.
    func localGraph(around relPath: String, depth: Int = 2, maxNodes: Int = 26) -> KBGraph {
        let edgeSet = undirectedEdges()
        let adj = Self.adjacency(of: edgeSet)
        // BFS from center.
        var visited: Set<String> = [relPath]
        var frontier: [String] = [relPath]
        for _ in 0..<max(0, depth) {
            var next: [String] = []
            for node in frontier {
                for n in adj[node] ?? [] where !visited.contains(n) {
                    visited.insert(n); next.append(n)
                }
            }
            frontier = next
        }
        // Degree across the full graph.
        let degree: (String) -> Int = { adj[$0]?.count ?? 0 }

        // Cap: always keep the center, then the highest-degree neighbours.
        var kept = Array(visited)
        if kept.count > maxNodes {
            kept = [relPath] + kept.filter { $0 != relPath }
                .sorted { degree($0) > degree($1) }
                .prefix(maxNodes - 1)
        }
        let keptSet = Set(kept)

        let nodes = kept.map { path in
            KBGraphNode(id: path,
                        label: KBNode.displayName(forPath: path),
                        group: KBEntityGroup.of(path, type: index.typeByFile[path]),
                        degree: degree(path),
                        isCenter: path == relPath)
        }
        let edges = edgeSet.filter { keptSet.contains($0.from) && keptSet.contains($0.to) }
        return KBGraph(nodes: nodes, edges: Array(edges))
    }

    /// Count of notes and unique links across the whole KB (for the overview).
    func graphStats() -> (notes: Int, links: Int) {
        let notes = tree.flatMap(\.allFiles).filter { $0.ext == "md" }.count
        return (notes, undirectedEdges().count)
    }

    /// The whole-KB graph: every markdown note plus the unique wikilink edges
    /// between them. Feeds the global graph on the overview.
    func fullGraph() -> KBGraph {
        let edgeSet = undirectedEdges()
        var degree: [String: Int] = [:]
        for e in edgeSet { degree[e.from, default: 0] += 1; degree[e.to, default: 0] += 1 }
        let nodes = tree.flatMap(\.allFiles).filter { $0.ext == "md" }.map { file in
            KBGraphNode(id: file.relativePath, label: file.displayName,
                        group: KBEntityGroup.of(file.relativePath, type: index.typeByFile[file.relativePath]),
                        degree: degree[file.relativePath] ?? 0, isCenter: false)
        }
        return KBGraph(nodes: nodes, edges: Array(edgeSet))
    }

    /// The overview's default seed: the most-connected notes across the whole
    /// KB, bounded so the map opens readable rather than as a full-vault
    /// hairball. Degree/grouping come from `fullGraph()`.
    func hubGraph(maxNodes: Int = 40) -> KBGraph {
        fullGraph().topHubs(maxNodes: maxNodes)
    }

    /// The overview's default hub cap; `reparse` precomputes stats for it.
    nonisolated static let defaultHubCap = 20

    /// One-pass network analysis for the overview, cached until the next
    /// reparse (the overview evaluates it on every body pass). The default
    /// cap is computed off the main actor during the reparse itself.
    func networkStats(hubCap: Int = KnowledgeBaseService.defaultHubCap) -> KBNetworkStats {
        if let c = networkStatsCache, c.generation == generation, c.hubCap == hubCap { return c.stats }
        let stats = Self.computeNetworkStats(tree: tree, index: index, hubCap: hubCap)
        networkStatsCache = (generation, hubCap, stats)
        return stats
    }

    /// Totals, orphans / weakly-linked / dangling / islands (health) and
    /// hubs / degree / per-type / components (insight), in one pass over the
    /// index's precomputed resolution and edges — pure, so `reparse` runs it
    /// off the main actor. Totals count every note; the rest counts live notes
    /// only, so an archived snapshot's links or a folder of receipts can't
    /// swamp the rows (see `KBNoteKind`).
    nonisolated static func computeNetworkStats(tree: [KBNode], index: KBIndex, hubCap: Int) -> KBNetworkStats {
        let allNotes = tree.flatMap(\.allFiles).filter { $0.ext == "md" }.map(\.relativePath)
        guard !allNotes.isEmpty else { return .empty }
        // Health and insight cover live notes and the links between them; archive
        // copies and paperwork are counted on their own (`KBNoteKind`).
        var archived: [String] = []
        var paperwork: [String] = []
        var notes: [String] = []
        for n in allNotes {
            switch KBNoteKind.of(n, type: index.typeByFile[n]) {
            case .live: notes.append(n)
            case .archived: archived.append(n)
            case .paperwork: paperwork.append(n)
            }
        }
        let live = Set(notes)
        let edgeSet = index.edges.filter { live.contains($0.from) && live.contains($0.to) }
        let adj = adjacency(of: edgeSet)
        let degree: (String) -> Int = { adj[$0]?.count ?? 0 }

        // Health: orphans / weakly-linked.
        let orphans = notes.filter { degree($0) == 0 }.sorted()
        let weaklyLinked = notes.filter { degree($0) == 1 }.sorted()

        // Health: dangling links — targets that are truly missing. Ticket ids
        // and files elsewhere in the vault (which Obsidian resolves) don't
        // count. `extractWikilinks` already de-dups targets per note, so each
        // (source, target) appears once.
        var dangling: [KBDanglingLink] = []
        for (source, targets) in index.outByFile where live.contains(source) {
            let resolved = index.resolvedOut[source] ?? []
            for (t, to) in zip(targets, resolved) where to == nil
                && !KBIndex.isTicketID(t) && !index.existsInVault(t) {
                dangling.append(KBDanglingLink(source: source, target: t))
            }
        }
        dangling.sort { $0.source != $1.source ? $0.source < $1.source : $0.target < $1.target }

        // Connected components (iterative DFS). Each is sorted, then ranked by
        // size desc and first path asc so the mainland is stable on ties.
        var seen = Set<String>()
        var components: [[String]] = []
        for start in notes where !seen.contains(start) {
            var comp: [String] = []
            var stack = [start]
            seen.insert(start)
            while let node = stack.popLast() {
                comp.append(node)
                for nb in adj[node] ?? [] where !seen.contains(nb) {
                    seen.insert(nb)
                    stack.append(nb)
                }
            }
            components.append(comp.sorted())
        }
        components.sort { $0.count != $1.count ? $0.count > $1.count : $0[0] < $1[0] }
        let clusters = components.filter { $0.count >= 2 }

        // Insight: degree summary, hubs, per-type.
        let topHubs = notes
            .filter { degree($0) > 0 }
            .sorted { degree($0) != degree($1) ? degree($0) > degree($1) : $0 < $1 }
            .prefix(hubCap)
            .map { KBHub(path: $0, degree: degree($0)) }
        var counts: [KBEntityGroup: Int] = [:]
        for n in notes { counts[KBEntityGroup.of(n, type: index.typeByFile[n]), default: 0] += 1 }

        return KBNetworkStats(
            noteCount: allNotes.count,
            linkCount: index.edges.count,
            orphans: orphans,
            weaklyLinked: weaklyLinked,
            dangling: dangling,
            islands: Array(clusters.dropFirst()),
            topHubs: Array(topHubs),
            avgDegree: notes.isEmpty ? 0 : Double(2 * edgeSet.count) / Double(notes.count),
            maxDegree: notes.map(degree).max() ?? 0,
            byType: KBEntityGroup.allCases.map { KBTypeCount(group: $0, count: counts[$0] ?? 0) },
            clusterCount: clusters.count,
            largestComponentSize: components.first?.count ?? 0,
            archived: archived.sorted(),
            paperwork: paperwork.sorted())
    }

    /// Full-text search across note names and contents (from the index's cached
    /// text — no disk reads), returning a snippet for the first matching line.
    /// Capped at 30 hits.
    func searchContent(_ query: String) -> [KBSearchHit] {
        Self.searchContent(query, tree: tree, index: index)
    }

    /// `searchContent` over a snapshot of the tree and index, so the sidebar
    /// search can run it off the main actor.
    nonisolated static func searchContent(_ query: String, tree: [KBNode], index: KBIndex) -> [KBSearchHit] {
        let q = query.lowercased()
        guard q.count >= 2 else { return [] }

        // A query that is exactly a tag (typed, or arrived from a chip click)
        // matches tag occurrences, not substrings — otherwise `#RELONE` also
        // reports every `#RELONEX` note, and tags are short enough that the
        // collisions are common.
        let tag = KBTag.normalized(query.trimmingCharacters(in: .whitespaces))
        let matches: (String) -> Bool = if let tag {
            { KBTag.tags(in: $0).contains(tag) }
        } else {
            { $0.lowercased().contains(q) }
        }

        var hits: [KBSearchHit] = []
        for file in tree.flatMap(\.allFiles) where file.ext == "md" {
            // A tag query is about content, so don't let a filename that merely
            // contains the letters masquerade as a hit.
            let nameMatch = tag == nil && (file.displayName.lowercased().contains(q)
                || file.relativePath.lowercased().contains(q))
            guard let text = index.textByFile[file.relativePath] else {
                if nameMatch {
                    hits.append(KBSearchHit(path: file.relativePath, name: file.displayName, snippet: ""))
                }
                continue
            }
            if let line = text.components(separatedBy: "\n").first(where: matches) {
                hits.append(KBSearchHit(path: file.relativePath, name: file.displayName,
                                        snippet: line.trimmingCharacters(in: .whitespaces).prefix(120).description))
            } else if nameMatch {
                hits.append(KBSearchHit(path: file.relativePath, name: file.displayName, snippet: ""))
            }
            if hits.count >= 30 { break }
        }
        return hits
    }

    // MARK: - Watching

    private func startWatching() {
        watchTask?.cancel()
        let stream = fileEvents.events(for: kbDirectory)
        watchID &+= 1
        let id = watchID
        isWatching = true
        watchTask = Task { [weak self] in
            for await _ in stream {
                guard let self else { return }
                self.scanSoon()
            }
            // The stream ended by itself: nothing is watching any more, so
            // the next visit to the page scans again.
            if let self, self.watchID == id { self.isWatching = false }
        }
    }

    /// Scan a quarter of a second after the first of a burst of file events,
    /// so the burst costs one scan. The wait is never restarted by a later
    /// event: notes written without a pause still reach the tree.
    private func scanSoon() {
        guard scanTimer == nil else { return }
        scanTimer = Task { [weak self] in
            try? await Task.sleep(nanoseconds: 250_000_000)
            guard let self else { return }
            self.scanTimer = nil
            self.reparse()
        }
    }

    deinit {
        watchTask?.cancel()
        scanTimer?.cancel()
        scanTask?.cancel()
    }
}
