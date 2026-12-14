import Foundation

/// How the tree's top level is laid out: the folders of notes about the
/// reader's own world first, in a fixed order, then one group holding
/// everything else (indexes, queues, loose notes, and on layout v1 Scout's
/// logs and audits), closed until asked for. Which folder is which comes
/// from `KBEntityGroup`, the rule that colours the map, so the two can't
/// disagree. A knowledge folder's index page kept beside it (`people.md`
/// beside `people/`) is listed inside it.
///
/// On layout v2 the top of the knowledge base holds one folder per space
/// (`work/`, `personal/`), and a space holds the knowledge folders. The
/// spaces come first, the default one leading, then the Scout-wide people
/// and organizations. `spaces` is what `VaultLayout.spaces(of:)` found,
/// lowercased; it is empty on layout v1, where nothing here changes. `v2`
/// says the vault is on layout v2: a fresh v2 vault can have no space folder
/// yet and is still v2 (nil: v2 when there are spaces, for callers that only
/// have those).
nonisolated enum KBTreeGrouping {
    /// The folders shown first, in this order.
    static let knowledgeOrder: [KBEntityGroup] = [.projects, .people, .topics, .sources, .personal]

    /// The group's row id. No file can have it: the tree skips dot-names.
    static let recordsPath = "knowledge-base/.scout-records"
    /// The group's name on screen, layout v1: Scout's logs and audits are in it.
    static let recordsTitle = "Scout's records"
    /// The group's name on layout v2. Scout's records live outside the
    /// knowledge base there (`scout/records/`), so the group holds the
    /// Scout-wide indexes and queues, the ontology and the Lab's pages.
    static let scoutWideTitle = "Indexes and queues"

    static func recordsTitle(spaces: Set<String>, v2: Bool? = nil) -> String {
        (v2 ?? !spaces.isEmpty) ? scoutWideTitle : recordsTitle
    }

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

    /// Where a top-level folder is listed among the folders shown first, or
    /// nil when it goes in the closed group. Spaces lead (the default one
    /// first), then the knowledge folders in `knowledgeOrder`; on layout v2
    /// the Scout-wide organizations follow the people.
    static func order(ofFolder relativePath: String, spaces: Set<String>, v2: Bool? = nil) -> Int? {
        let name = (relativePath as NSString).lastPathComponent.lowercased()
        if spaces.contains(name) { return name == VaultLayout.defaultSpace ? 0 : 1 }
        if v2 ?? !spaces.isEmpty, name == "organizations" { return 12 }
        guard let group = knowledgeGroup(ofFolder: relativePath), let i = knowledgeOrder.firstIndex(of: group) else {
            return nil
        }
        // projects 10, people 11, (organizations 12,) topics 13, sources 14, personal 15
        return i < 2 ? 10 + i : 11 + i
    }

    static func isRecordsGroup(_ node: KBNode) -> Bool { node.relativePath == recordsPath }

    /// The tree as the page draws it. A tree with none of the knowledge
    /// folders has nothing to tell apart, so it is drawn as it is, and the
    /// records group is left out when nothing would go in it.
    static func grouped(_ tree: [KBNode], spaces: Set<String> = [], v2: Bool? = nil) -> [KBNode] {
        var knowledge: [(order: Int, node: KBNode)] = []
        var rest: [KBNode] = []
        for node in tree {
            if node.isDirectory, let order = order(ofFolder: node.relativePath, spaces: spaces, v2: v2) {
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
                                 relativePath: recordsPath, name: recordsTitle(spaces: spaces, v2: v2), ext: "",
                                 children: records)]
    }

    /// Whether a note at `path` would go in the records group, by its path
    /// alone: the answer for a note the tree hasn't picked up yet.
    static func isRecord(_ path: String, spaces: Set<String> = [], v2: Bool? = nil) -> Bool {
        let parts = path.split(separator: "/", omittingEmptySubsequences: true)
        guard parts.count >= 2 else { return false }
        // A loose note at the top of the knowledge base.
        if parts.count == 2 { return true }
        return order(ofFolder: "\(parts[0])/\(parts[1])", spaces: spaces, v2: v2) == nil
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
    static func rowsToOpen(for path: String, in tree: [KBNode], spaces: Set<String> = [], v2: Bool? = nil) -> Set<String> {
        let parts = path.components(separatedBy: "/")
        var rows = Set<String>()
        if parts.count > 1 {
            for i in 1..<parts.count { rows.insert(parts[0..<i].joined(separator: "/")) }
        }
        let holding = KBTreeKeyboard.ancestors(of: path, in: grouped(tree, spaces: spaces, v2: v2))
        rows.formUnion(holding)
        // A note the tree doesn't hold yet (just created) is placed by its path.
        if holding.isEmpty, isRecord(path, spaces: spaces, v2: v2) { rows.insert(recordsPath) }
        return rows
    }

    /// Whether a closed row holds a note with an unsaved draft.
    static func containsDraft(under node: KBNode, in draftPaths: Set<String>) -> Bool {
        KBDraftStore.containsDraft(under: node.relativePath, in: draftPaths)
            || draftPaths.contains { holds($0, in: node) }
    }
}
