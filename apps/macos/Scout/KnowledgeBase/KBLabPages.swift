import Foundation

/// The Lab's pages (`knowledge-base/lab/`) are read-only in the Knowledge
/// Base. The Lab tab changes them, through the engine (`LabWriter`).
///
/// Why: research runs act only on owner comments the engine has a record of,
/// and that record can't see a deletion. A comment deleted by editing the page
/// could be pasted back by a run and read as the owner's again; renaming a
/// thread's page would quietly unverify every comment on it. So the Knowledge
/// Base reads, maps, searches and follows links into Lab pages, but never
/// edits, drafts, deletes, renames or rewrites links in them.
///
/// `KnowledgeBaseFileWriter` is the choke point (every KB write goes through
/// it and refuses a Lab path, and won't delete or move the folder holding the
/// Lab); the reader shows `notice` instead of taking comments or fixes.
/// Both ask `contains(_:scoutDirectory:)`.
nonisolated enum KBLabPages {
    /// The Lab's folder, relative to the Scout folder.
    static let folder = "knowledge-base/lab"

    /// What the editor says on a Lab page, in the Knowledge Base and in the Lab itself.
    static let notice = "Lab pages are read-only. To ask for a change, comment on the thread in the Lab."

    /// Whether `relativePath` (relative to the Scout folder, as the tree and
    /// the index have it) is the Lab folder or inside it.
    ///
    /// Case-insensitive on purpose: the Mac's default disk is, so
    /// `knowledge-base/LAB/x.md` is the Lab's own file. On a case-sensitive
    /// volume a separate `LAB/` folder is refused too, which fails closed.
    static func contains(relativePath: String) -> Bool {
        let path = normalized(relativePath)
        return path == folder || path.hasPrefix(folder + "/")
    }

    /// Whether `relativePath` is a folder the Lab lies inside
    /// (`knowledge-base`): deleting or moving it would take the Lab with it.
    static func holds(relativePath: String) -> Bool {
        let path = normalized(relativePath)
        return path.isEmpty || folder.hasPrefix(path + "/")
    }

    /// Whether `url` is a Lab page (or the Lab folder) of the vault at
    /// `scoutDirectory`. The one test the editor, the draft store and the
    /// writer all use, so what shows editable is what saves.
    ///
    /// Symlinks are resolved both on the whole path and on its folder (a
    /// rename's destination doesn't exist yet), and any of them landing in
    /// the Lab counts: a note that is a symlink into the Lab is a Lab page,
    /// and so is a note in a folder symlinked into it. `..` segments are
    /// collapsed first.
    static func contains(_ url: URL, scoutDirectory: URL) -> Bool {
        relativeCandidates(url, scoutDirectory: scoutDirectory, viaFolder: true).contains { contains(relativePath: $0) }
    }

    /// Whether `url` is a folder the Lab lies inside, in the vault at
    /// `scoutDirectory`: the knowledge base itself.
    static func holds(_ url: URL, scoutDirectory: URL) -> Bool {
        relativeCandidates(url, scoutDirectory: scoutDirectory, viaFolder: false).contains { holds(relativePath: $0) }
    }

    /// `url`'s path relative to the Scout folder, as written, symlinks
    /// resolved, and (for a path that may not exist yet) its folder resolved.
    private static func relativeCandidates(_ url: URL, scoutDirectory: URL, viaFolder: Bool) -> [String] {
        let root = scoutDirectory.resolvingSymlinksInPath().standardizedFileURL.path
        var paths = [url.resolvingSymlinksInPath().standardizedFileURL.path, url.standardizedFileURL.path]
        if viaFolder {
            paths.append(url.deletingLastPathComponent().resolvingSymlinksInPath().standardizedFileURL
                .appendingPathComponent(url.lastPathComponent).path)
        }
        return paths.compactMap { relative($0, to: root) }
    }

    private static func normalized(_ relativePath: String) -> String {
        var path = relativePath.lowercased()
        while path.hasPrefix("./") { path.removeFirst(2) }
        while path.hasSuffix("/") { path.removeLast() }
        return path
    }

    /// `path` relative to `root`; "" for `root` itself; nil outside it.
    private static func relative(_ path: String, to root: String) -> String? {
        let bare = root.hasSuffix("/") ? String(root.dropLast()) : root
        if path.lowercased() == bare.lowercased() { return "" }
        let prefix = bare + "/"
        guard path.lowercased().hasPrefix(prefix.lowercased()) else { return nil }
        return String(path.dropFirst(prefix.count))
    }
}
