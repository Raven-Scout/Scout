import Foundation

/// How the tree's top level is laid out: the folders of notes about the
/// reader's own world first, in a fixed order, then one group holding
/// everything else (logs, audits, queues, loose notes), closed until asked
/// for. Which folder is which comes from `KBEntityGroup`, the rule that
/// colours the map, so the two can't disagree. A knowledge folder's index
/// page kept beside it (`people.md` beside `people/`) is listed inside it.
nonisolated enum KBTreeGrouping {
    /// The folders shown first, in this order.
    static let knowledgeOrder: [KBEntityGroup] = [.projects, .people, .topics, .sources, .personal]

    /// The group's row id. No file can have it: the tree skips dot-names.
    static let recordsPath = "knowledge-base/.scout-records"
    /// The group's name on screen.
    static let recordsTitle = "Scout's records"

    /// The knowledge group a top-level folder belongs to, or nil when it
    /// goes in the records group. A folder `KBEntityGroup` has no rule for
    /// is one of those.
    static func knowledgeGroup(ofFolder relativePath: String) -> KBEntityGroup? {
        // Classify a note inside it: `KBEntityGroup` reads a note's folders.
        let group = KBEntityGroup.of(relativePath + "/note.md")
        return knowledgeOrder.contains(group) ? group : nil
    }

    static func knowledgeGroup(ofTopLevel node: KBNode) -> KBEntityGroup? {
        node.isDirectory ? knowledgeGroup(ofFolder: node.relativePath) : nil
    }

    static func isRecordsGroup(_ node: KBNode) -> Bool { node.relativePath == recordsPath }

    /// The tree as the page draws it. A tree with none of the knowledge
    /// folders has nothing to tell apart, so it is drawn as it is, and the
    /// records group is left out when nothing would go in it.
    static func grouped(_ tree: [KBNode]) -> [KBNode] {
        var knowledge: [(order: Int, node: KBNode)] = []
        var rest: [KBNode] = []
        for node in tree {
            if let group = knowledgeGroup(ofTopLevel: node), let order = knowledgeOrder.firstIndex(of: group) {
                knowledge.append((order, node))
            } else {
                rest.append(node)
            }
        }
        guard !knowledge.isEmpty else { return tree }
        // An index page named for a knowledge folder (`people.md` beside
        // `people/`) is reached through that folder: listed first inside it.
        var records: [KBNode] = []
        for node in rest {
            let stem = node.displayName.lowercased()
            if !node.isDirectory, node.ext == "md",
               let i = knowledge.firstIndex(where: { $0.node.name.lowercased() == stem }) {
                let folder = knowledge[i].node
                knowledge[i].node = KBNode(kind: .directory, url: folder.url, relativePath: folder.relativePath,
                                           name: folder.name, ext: "", children: [node] + folder.children)
            } else {
                records.append(node)
            }
        }
        let ordered = knowledge
            .sorted { $0.order != $1.order ? $0.order < $1.order : $0.node.relativePath < $1.node.relativePath }
            .map(\.node)
        guard let first = records.first else { return ordered }
        return ordered + [KBNode(kind: .directory, url: first.url.deletingLastPathComponent(),
                                 relativePath: recordsPath, name: recordsTitle, ext: "", children: records)]
    }

    /// Whether a note at `path` would go in the records group, by its path
    /// alone: the answer for a note the tree hasn't picked up yet.
    static func isRecord(_ path: String) -> Bool {
        let parts = path.split(separator: "/", omittingEmptySubsequences: true)
        guard parts.count >= 2 else { return false }
        // A loose note at the top of the knowledge base.
        if parts.count == 2 { return true }
        return knowledgeGroup(ofFolder: "\(parts[0])/\(parts[1])") == nil
    }

    /// Whether the row `node` holds `path` in a way its own path doesn't
    /// show: a row directly under it, or under one of its folders. That is
    /// how the records group holds everything in it (its id is no part of
    /// their paths) and how a knowledge folder holds its index page.
    static func holds(_ path: String, in node: KBNode) -> Bool {
        node.children.contains { $0.relativePath == path || ($0.isDirectory && path.hasPrefix($0.relativePath + "/")) }
    }

    /// The rows to open so the note at `path` is drawn: every folder on its
    /// path, and whatever else holds it in the tree as drawn (the records
    /// group, or the folder an index page is listed in).
    static func rowsToOpen(for path: String, in tree: [KBNode]) -> Set<String> {
        let parts = path.components(separatedBy: "/")
        var rows = Set<String>()
        if parts.count > 1 {
            for i in 1..<parts.count { rows.insert(parts[0..<i].joined(separator: "/")) }
        }
        let holding = KBTreeKeyboard.ancestors(of: path, in: grouped(tree))
        rows.formUnion(holding)
        // A note the tree doesn't hold yet (just created) is placed by its path.
        if holding.isEmpty, isRecord(path) { rows.insert(recordsPath) }
        return rows
    }

    /// Whether a closed row holds a note with an unsaved draft.
    static func containsDraft(under node: KBNode, in draftPaths: Set<String>) -> Bool {
        KBDraftStore.containsDraft(under: node.relativePath, in: draftPaths)
            || draftPaths.contains { holds($0, in: node) }
    }
}
